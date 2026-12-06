"""Historique court des mesures d'une application (fiche de la page App').

`docker stats --no-stream` ne donne qu'un instantané : CPU et mémoire du
moment, et des compteurs réseau / disque CUMULÉS depuis le démarrage de chaque
conteneur. Pour dessiner les mini-courbes de la fiche, la page relit ces
mesures à intervalle régulier (seulement quand elle est affichée) et les
range ici, par application, en mémoire vive seulement.

Débits : différence de deux compteurs cumulés divisée par le temps écoulé.
Un compteur qui RECULE veut dire qu'un conteneur a redémarré (remise à zéro) :
le débit de cet intervalle est inconnu, on le compte 0 plutôt que d'afficher
un débit négatif absurde.
"""
from __future__ import annotations

import re as _re
from collections import deque
from dataclasses import dataclass

# 10 s entre deux lectures × 60 points = 10 minutes de tendance.
NB_POINTS_MAX = 60


@dataclass(frozen=True)
class Echantillon:
    """Somme des mesures de tous les conteneurs d'une application, à l'instant `t`."""

    t: float              # secondes (horloge monotone de l'appli)
    cpu_pct: float
    mem_octets: int
    net_recu: int         # cumulés
    net_envoye: int
    disque_lu: int
    disque_ecrit: int


def echantillon_application(t: float, stats, noms) -> Echantillon | None:
    """Additionne les stats des conteneurs `noms`. None si aucun n'a de mesure
    (application arrêtée : pas de point plutôt qu'un faux zéro)."""
    connus = [stats[n] for n in noms if n in stats]
    if not connus:
        return None
    return Echantillon(
        t=t,
        cpu_pct=sum(s.cpu_pct for s in connus),
        mem_octets=sum(s.mem_octets for s in connus),
        net_recu=sum(s.net_recu for s in connus),
        net_envoye=sum(s.net_envoye for s in connus),
        disque_lu=sum(s.disque_lu for s in connus),
        disque_ecrit=sum(s.disque_ecrit for s in connus),
    )


def _debit(avant: int, apres: int, duree: float) -> float:
    """Octets/s entre deux compteurs cumulés ; compteur remis à zéro → 0."""
    if duree <= 0 or apres < avant:
        return 0.0
    return (apres - avant) / duree


@dataclass
class Series:
    """Ce que dessinent les tuiles : une liste de valeurs par mesure."""

    cpu: list[float]
    memoire: list[float]
    disque: list[float]    # lecture + écriture, octets/s
    reseau: list[float]    # reçu + envoyé, octets/s


class HistoriqueStats:
    """Échantillons récents par application (clé = identifiant d'application)."""

    def __init__(self, nb_points: int = NB_POINTS_MAX):
        self._nb_points = nb_points
        self._par_app: dict[str, deque[Echantillon]] = {}

    def ajouter(self, cle: str, echantillon: Echantillon | None) -> None:
        if echantillon is None:
            return
        file = self._par_app.setdefault(cle, deque(maxlen=self._nb_points))
        # Deux réponses pour le même instant (rafraîchissement manuel pendant
        # une lecture automatique) : on garde la plus récente.
        if file and echantillon.t - file[-1].t < 1:
            file.pop()
        file.append(echantillon)

    def oublier_tout(self) -> None:
        """Changement de serveur : l'historique de l'autre machine n'a plus de sens."""
        self._par_app.clear()

    def series(self, cle: str) -> Series:
        file = list(self._par_app.get(cle, ()))
        cpu = [e.cpu_pct for e in file]
        memoire = [float(e.mem_octets) for e in file]
        disque, reseau = [], []
        for avant, apres in zip(file, file[1:]):
            duree = apres.t - avant.t
            disque.append(_debit(avant.disque_lu, apres.disque_lu, duree)
                          + _debit(avant.disque_ecrit, apres.disque_ecrit, duree))
            reseau.append(_debit(avant.net_recu, apres.net_recu, duree)
                          + _debit(avant.net_envoye, apres.net_envoye, duree))
        return Series(cpu=cpu, memoire=memoire, disque=disque, reseau=reseau)


def _nombre_fr(valeur: float) -> str:
    """1 décimale, virgule française."""
    return f"{valeur:.1f}".replace(".", ",")


def octets_lisibles(octets: float) -> str:
    """Octets → « 144,3 Mio » (unités binaires, comme `docker stats`)."""
    valeur = float(max(0.0, octets))
    for unite in ("o", "Kio", "Mio", "Gio"):
        if valeur < 1024:
            return f"{int(valeur)} o" if unite == "o" else f"{_nombre_fr(valeur)} {unite}"
        valeur /= 1024
    return f"{_nombre_fr(valeur)} Tio"


def debit_lisible(octets_par_s: float | None) -> str:
    """Octets/s → « 12,4 Ko/s ». None (une seule lecture) → « — »."""
    if octets_par_s is None:
        return "—"
    valeur = float(max(0.0, octets_par_s))
    for unite in ("o/s", "Ko/s", "Mo/s"):
        if valeur < 1000:
            return f"{int(valeur)} {unite}" if unite == "o/s" else f"{_nombre_fr(valeur)} {unite}"
        valeur /= 1000
    return f"{_nombre_fr(valeur)} Go/s"


def pourcentage_lisible(valeur: float) -> str:
    return f"{_nombre_fr(valeur)} %"


# ---------------------------------------------------------------------------
#  Textes de `docker ps` traduits pour la fiche
# ---------------------------------------------------------------------------
_UNITES_DUREE = {
    "second": ("seconde", "secondes"), "minute": ("minute", "minutes"),
    "hour": ("heure", "heures"), "day": ("jour", "jours"),
    "week": ("semaine", "semaines"), "month": ("mois", "mois"),
    "year": ("an", "ans"),
}
_RE_DUREE = _re.compile(
    r"(about\s+an?|less\s+than\s+an?|\d+)\s+(second|minute|hour|day|week|month|year)s?",
    _re.IGNORECASE,
)


def _duree_fr(texte: str) -> str:
    """« 2 weeks » → « 2 semaines » ; « About an hour » → « environ 1 heure »."""
    correspondance = _RE_DUREE.search(texte)
    if correspondance is None:
        return ""
    quantite = " ".join(correspondance.group(1).lower().split())
    singulier, pluriel = _UNITES_DUREE[correspondance.group(2).lower()]
    if quantite.startswith("less than"):
        return f"moins d'une {singulier}" if singulier in ("seconde", "minute", "heure", "semaine") \
            else f"moins d'un {singulier}"
    if quantite.startswith("about"):
        return f"environ 1 {singulier}"
    nombre = int(quantite)
    return f"{nombre} {singulier if nombre <= 1 else pluriel}"


def depuis_docker_fr(status_text: str) -> str:
    """Colonne « Depuis » : durée en marche, ou depuis quand le conteneur est arrêté.

    « Up 2 weeks (healthy) » → « 2 semaines » ; « Exited (0) 3 hours ago » →
    « arrêté il y a 3 heures » ; « Created » → « jamais démarré ». Texte
    inconnu : rendu tel quel plutôt que perdu.
    """
    brut = " ".join(str(status_text or "").replace(" ", " ").split())
    bas = brut.lower()
    if not brut:
        return "—"
    if bas.startswith("up "):
        return _duree_fr(brut) or brut
    if bas.startswith(("exited", "dead")):
        duree = _duree_fr(brut)
        return f"arrêté il y a {duree}" if duree else "arrêté"
    if bas.startswith("restarting"):
        return "redémarre"
    if bas.startswith("created"):
        return "jamais démarré"
    return brut


_RE_DATE_DOCKER = _re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})")


def date_docker_fr(created_at: str) -> str:
    """« 2026-07-01 09:12:03 +0200 CEST » → « 01/07/2026 » (JJ/MM/AAAA). Illisible → « — »."""
    correspondance = _RE_DATE_DOCKER.match(str(created_at or ""))
    if correspondance is None:
        return "—"
    annee, mois, jour = correspondance.groups()
    return f"{jour}/{mois}/{annee}"


def ports_lisibles(ports: str) -> list[str]:
    """Champ Ports de `docker ps` → une ligne par publication, sans doublon IPv6.

    « 0.0.0.0:80->80/tcp, [::]:80->80/tcp, 127.0.0.1:81->81/tcp » →
    [« 0.0.0.0:80 → 80/tcp », « 127.0.0.1:81 → 81/tcp »]. Un port seulement
    exposé (« 5432/tcp ») est gardé tel quel.
    """
    lignes: list[str] = []
    vus: set[str] = set()
    for morceau in str(ports or "").split(","):
        morceau = morceau.strip()
        if not morceau:
            continue
        if "->" in morceau:
            hote, interne = morceau.split("->", 1)
            port_hote = hote.rsplit(":", 1)[-1]
            # « [::]:80 » double « 0.0.0.0:80 » : même port, autre famille d'adresses.
            if hote.startswith("[::]") and f"{port_hote}->{interne}" in vus:
                continue
            vus.add(f"{port_hote}->{interne}")
            lignes.append(f"{hote} → {interne}")
        else:
            lignes.append(morceau)
    return lignes
