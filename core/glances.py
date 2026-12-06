"""core/glances.py — supervision avancée via l'API REST de Glances (marge dashboard).

Pur et testable (aucun Qt), sur le modèle de `core/apt.py`/`core/diagnostic.py`.

Glances n'est PAS un prérequis de l'appli : ce module ne fait rien tant qu'un
conteneur Glances n'est pas détecté parmi ceux déjà listés par le tableau de
bord (`docker ps`, brique 01) — aucune commande dédiée à la détection, donc
aucun coût quand il est absent.

Une fois détecté, une seule commande groupée (`/api/4/all`) ramène tous les
plugins en un aller-retour, sur le modèle déjà établi par
`core.services_exemples._GLANCES` (`docker exec … python3 -c "urllib.request…"` :
l'image Glances embarque nécessairement Python, donc pas de second collecteur
à démarrer ni de port à exposer).

RÈGLE — ne pas confondre avec `glanceapp/glance` (tableau de bord "Glance",
sans "s", aucun rapport) : la détection ancre le motif sur `glances`, jamais
sur le simple mot `glance`.

S.M.A.R.T. n'est PAS lu ici (retiré le 16/11/2026, brique 79) : l'image
`nicolargo/glances:latest` posée par le parcours n'a pas le plugin `smart`
(`/api/4/smart` répond 400 sur le vrai serveur) et son conteneur n'a aucun
accès aux disques. L'état physique des disques se lira par `smartctl` sur
l'hôte, pas à travers Glances.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime

from core.fichiers_proteges import ecrire_json, lire_json

# ============================================================================
#                                DÉTECTION
# ============================================================================
# Ancré : "glances" en fin de nom d'image ou suivi de ":tag" — ne matche jamais
# "glanceapp/glance" (le tableau de bord "Glance", sans rapport).
_RE_IMAGE_GLANCES = re.compile(r"(?:^|/)glances(?::|$)", re.IGNORECASE)


def detecter_conteneur(containers) -> str:
    """Cherche un conteneur Glances parmi ceux déjà listés (`ContainerInfo`).

    Retourne son nom, ou "" si aucun. Ne fait AUCUN appel réseau/SSH : se base
    uniquement sur la liste déjà obtenue par le tableau de bord — la détection
    ne coûte donc jamais rien de plus qu'un `docker ps` déjà en cours.
    """
    for conteneur in containers:
        if not getattr(conteneur, "running", False):
            continue
        if _RE_IMAGE_GLANCES.search(getattr(conteneur, "image", "") or ""):
            return conteneur.name
    return ""


# Nom fixe (pas une regex d'image) : contrairement à Glances, l'image du
# collecteur (`python:3-alpine`, brique 75) est trop générique pour servir de
# signature — n'importe quel autre conteneur pourrait la partager. Le nom, lui,
# est entièrement sous notre contrôle (posé par notre propre compose).
NOM_CONTENEUR_COLLECTEUR = "glances_historique"


def detecter_collecteur(containers) -> str:
    """Jumeau de `detecter_conteneur` pour le collecteur d'historique optionnel
    (brique 75) : même principe (aucun appel réseau, données `docker ps` déjà
    en main), mais reconnaissance par nom de conteneur exact plutôt que par
    image."""
    for conteneur in containers:
        if not getattr(conteneur, "running", False):
            continue
        if getattr(conteneur, "name", "") == NOM_CONTENEUR_COLLECTEUR:
            return conteneur.name
    return ""


# ============================================================================
#                          CONSTRUCTEUR DE COMMANDE
# ============================================================================
def build_snapshot_cmd(conteneur: str) -> str:
    """Un seul aller-retour groupé : tous les plugins Glances en un `docker exec`."""
    script = (
        "import urllib.request; "
        "print(urllib.request.urlopen("
        "'http://127.0.0.1:61208/api/4/all', timeout=5).read().decode())"
    )
    return f"docker exec {shlex.quote(conteneur)} python3 -c {shlex.quote(script)}"


# ============================================================================
#                                DATACLASSES
# ============================================================================
@dataclass
class Charge:
    min1: float = 0.0
    min5: float = 0.0
    min15: float = 0.0
    coeurs: int = 0


@dataclass
class InterfaceReseau:
    nom: str
    rx_kbps: float
    tx_kbps: float


@dataclass
class DisqueIO:
    nom: str
    lecture_kbps: float
    ecriture_kbps: float


@dataclass
class Capteur:
    label: str
    valeur: float
    unite: str
    type: str = ""


@dataclass
class Processus:
    pid: int
    nom: str
    cpu_pct: float
    mem_pct: float


@dataclass
class GlancesSnapshot:
    ok: bool = False
    charge: Charge | None = None
    reseau: list = field(default_factory=list)          # list[InterfaceReseau]
    disques_io: list = field(default_factory=list)       # list[DisqueIO]
    capteurs: list = field(default_factory=list)         # list[Capteur]
    processus: list = field(default_factory=list)        # list[Processus]


def snapshot_vide() -> GlancesSnapshot:
    return GlancesSnapshot(ok=False)


# ============================================================================
#                                  PARSEURS
# ============================================================================
def _nombre(valeur, defaut: float = 0.0) -> float:
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return defaut


def _debit_kbps(item: dict, cle_octets: str) -> float:
    """Octets/s → Ko/s, tolérant à plusieurs formes de champ Glances.

    Cherche d'abord un champ déjà calculé (`<cle>_rate_per_sec`), sinon reconstruit
    depuis les octets bruts et `time_since_update` — jamais de division par zéro.
    """
    rate = item.get(f"{cle_octets}_rate_per_sec")
    if rate is not None:
        return _nombre(rate) / 1024
    octets = _nombre(item.get(cle_octets))
    duree = _nombre(item.get("time_since_update"), 1.0) or 1.0
    return (octets / duree) / 1024


def _parser_charge(donnees) -> Charge | None:
    if not isinstance(donnees, dict):
        return None
    return Charge(
        min1=_nombre(donnees.get("min1")),
        min5=_nombre(donnees.get("min5")),
        min15=_nombre(donnees.get("min15")),
        coeurs=int(_nombre(donnees.get("cpucore"))),
    )


def _parser_reseau(donnees) -> list[InterfaceReseau]:
    if not isinstance(donnees, list):
        return []
    resultats = []
    for item in donnees:
        if not isinstance(item, dict):
            continue
        nom = str(item.get("interface_name") or item.get("key") or "?")
        if nom == "lo":
            continue
        resultats.append(InterfaceReseau(
            nom=nom,
            rx_kbps=_debit_kbps(item, "bytes_recv"),
            tx_kbps=_debit_kbps(item, "bytes_sent"),
        ))
    return resultats


def _parser_diskio(donnees) -> list[DisqueIO]:
    if not isinstance(donnees, list):
        return []
    resultats = []
    for item in donnees:
        if not isinstance(item, dict):
            continue
        nom = str(item.get("disk_name") or item.get("key") or "?")
        resultats.append(DisqueIO(
            nom=nom,
            lecture_kbps=_debit_kbps(item, "read_bytes"),
            ecriture_kbps=_debit_kbps(item, "write_bytes"),
        ))
    return resultats


def _parser_capteurs(donnees) -> list[Capteur]:
    if not isinstance(donnees, list):
        return []
    resultats = []
    for item in donnees:
        if not isinstance(item, dict):
            continue
        resultats.append(Capteur(
            label=str(item.get("label") or "?"),
            valeur=_nombre(item.get("value")),
            unite=str(item.get("unit") or ""),
            type=str(item.get("type") or ""),
        ))
    return resultats


def _parser_processus(donnees) -> list[Processus]:
    if not isinstance(donnees, list):
        return []
    resultats = []
    for item in donnees:
        if not isinstance(item, dict):
            continue
        nom = item.get("name") or "?"
        if nom == "?":
            cmdline = item.get("cmdline")
            if isinstance(cmdline, list) and cmdline:
                nom = cmdline[0]
        resultats.append(Processus(
            pid=int(_nombre(item.get("pid"))),
            nom=str(nom),
            cpu_pct=_nombre(item.get("cpu_percent")),
            mem_pct=_nombre(item.get("memory_percent")),
        ))
    return sorted(resultats, key=lambda p: p.cpu_pct, reverse=True)


def parser_snapshot(texte: str) -> GlancesSnapshot:
    """Sortie JSON de `/api/4/all` → `GlancesSnapshot`. Jamais d'exception :
    une sortie vide/illisible retombe sur un instantané `ok=False`."""
    try:
        donnees = json.loads(texte)
    except (TypeError, ValueError):
        return snapshot_vide()
    if not isinstance(donnees, dict):
        return snapshot_vide()
    return GlancesSnapshot(
        ok=True,
        charge=_parser_charge(donnees.get("load")),
        reseau=_parser_reseau(donnees.get("network")),
        disques_io=_parser_diskio(donnees.get("diskio")),
        capteurs=_parser_capteurs(donnees.get("sensors")),
        processus=_parser_processus(donnees.get("processlist")),
    )


# ============================================================================
#                          AGRÉGATS (pour les tuiles)
# ============================================================================
def charge_ratio(charge: Charge | None) -> float:
    """min5 rapporté au nombre de cœurs — 1.0 = machine pleinement chargée."""
    if not charge or not charge.coeurs:
        return 0.0
    return charge.min5 / charge.coeurs


def niveau_charge(ratio: float) -> str:
    """ok < 70 % d'un cœur en moyenne, warning < 100 %, danger au-delà."""
    if ratio < 0.7:
        return "ok"
    if ratio < 1.0:
        return "warning"
    return "danger"


def total_reseau_kbps(reseau: list) -> tuple[float, float]:
    """(rx, tx) cumulés sur toutes les interfaces (hors boucle locale)."""
    return (
        sum(i.rx_kbps for i in reseau),
        sum(i.tx_kbps for i in reseau),
    )


def total_diskio_kbps(disques: list) -> tuple[float, float]:
    """(lecture, écriture) cumulées sur tous les disques."""
    return (
        sum(d.lecture_kbps for d in disques),
        sum(d.ecriture_kbps for d in disques),
    )


def capteur_temperature_max(capteurs: list) -> Capteur | None:
    """Le capteur de température le plus chaud, ou None si aucun."""
    temperatures = [c for c in capteurs if c.type == "temperature_core" or (
        not c.type and c.unite in ("C", "°C")
    )]
    if not temperatures:
        return None
    return max(temperatures, key=lambda c: c.valeur)


def niveau_temperature(valeur: float) -> str:
    """ok < 70 °C, warning < 85 °C, danger au-delà (seuils CPU courants)."""
    if valeur < 70:
        return "ok"
    if valeur < 85:
        return "warning"
    return "danger"


def formater_kbps(kbps: float) -> str:
    """Débit lisible : « 0,4 Ko/s », « 512 Ko/s » ou « 3,2 Mo/s » (jamais de
    négatif affiché). Une décimale sous 10 Ko/s : arrondir un débit calme à
    « 0 Ko/s » masque justement le fait qu'il n'y a presque rien à voir."""
    kbps = max(0.0, kbps)
    # Virgule décimale française (« 3,2 Mo/s »), comme le reste de l'interface.
    if kbps < 10:
        return f"{kbps:.1f} Ko/s".replace(".", ",")
    if kbps < 1024:
        return f"{kbps:.0f} Ko/s"
    return f"{kbps / 1024:.1f} Mo/s".replace(".", ",")


# ============================================================================
#                    HISTORIQUE (pour les courbes, par profil)
# ============================================================================
# Un point toutes les ~10 s (cadence du tableau de bord) : 300 points ≈ 50 min
# d'historique, largement assez pour une courbe de tendance récente — pas un
# outil de supervision long terme (Glances/Kuma existent déjà pour ça).
MAX_POINTS = 300

# Rétention du fichier écrit par le collecteur optionnel (brique 75) : celui-ci
# échantillonne toutes les ~20 s en continu (pas seulement pendant que l'appli
# est ouverte), donc une fenêtre plus longue a du sens — ~3 jours, assez pour
# couvrir un week-end sans ouvrir l'appli, sans faire grossir le fichier à
# l'infini. Doit rester en phase avec `MAX_POINTS_SERVEUR` du script embarqué
# dans `parcours/docker_apps.py` (`_SCRIPT_COLLECTE`).
MAX_POINTS_SERVEUR = 3 * 24 * 3600 // 20

FORMAT_HORODATAGE = "%Y-%m-%dT%H:%M:%S"


def historique_json_path(config) -> str:
    """Calqué sur `evenements_json_path` : un historique par serveur."""
    dossier = getattr(config, "chemin_donnees_profil", None)
    if callable(dossier):
        return os.path.join(dossier(), "glances_historique.json")
    return os.path.join(os.path.dirname(os.path.abspath(config.path)), "glances_historique.json")


def point_depuis_snapshot(snapshot: GlancesSnapshot, horodatage: str | None = None) -> dict:
    """Un instantané → le point compact qu'on garde dans l'historique.

    `charge_pct` : la charge 5 min rapportée à la capacité de la machine
    (`charge_ratio` × 100) — le load average UNIX brut (`charge_min5`, gardé
    pour qui le préfère) ne dit rien à qui ne sait pas combien de cœurs ce
    serveur a ; le pourcentage, lui, se lit comme le reste de l'appli (RAM,
    disques).

    `temperature_max`/`temperature_label` (brique 75) : champ additif — un
    historique local écrit avant cette brique reste lisible (`dict.get(...)`
    côté lecture/affichage).
    """
    rx, tx = total_reseau_kbps(snapshot.reseau)
    lecture, ecriture = total_diskio_kbps(snapshot.disques_io)
    capteur = capteur_temperature_max(snapshot.capteurs)
    return {
        "horodatage": horodatage or datetime.now().strftime(FORMAT_HORODATAGE),
        "charge_min5": snapshot.charge.min5 if snapshot.charge else 0.0,
        "charge_pct": charge_ratio(snapshot.charge) * 100,
        "reseau_rx_kbps": rx,
        "reseau_tx_kbps": tx,
        "disque_lecture_kbps": lecture,
        "disque_ecriture_kbps": ecriture,
        "temperature_max": capteur.valeur if capteur else 0.0,
        "temperature_label": capteur.label if capteur else "",
    }


def dernier_depuis_snapshot(snapshot: GlancesSnapshot, horodatage: str | None = None) -> dict:
    """L'instantané « dernier » (brique 75) : ce qui ne se prête pas à une
    courbe (processus) — toujours REMPLACÉ, jamais historisé point par point.
    Jumeau de `point_depuis_snapshot` pour la partie non-scalaire."""
    capteur = capteur_temperature_max(snapshot.capteurs)
    return {
        "horodatage": horodatage or datetime.now().strftime(FORMAT_HORODATAGE),
        "temperature_max": capteur.valeur if capteur else 0.0,
        "temperature_label": capteur.label if capteur else "",
        "processus": [
            {"nom": p.nom, "cpu_pct": p.cpu_pct, "mem_pct": p.mem_pct}
            for p in snapshot.processus[:5]
        ],
    }


def _filtrer_points(donnees, max_points: int = MAX_POINTS) -> list[dict]:
    """Ne garde que les dicts d'une liste, tronqués aux `max_points` plus
    récents — partagé par la lecture locale (fichier) et la lecture serveur
    (texte reçu par SSH), jamais d'exception si `donnees` n'est pas une liste."""
    if not isinstance(donnees, list):
        return []
    return [p for p in donnees if isinstance(p, dict)][-max_points:]


def charger_historique(chemin: str) -> list[dict]:
    """Fichier absent/corrompu → liste vide, jamais d'exception (commodité, pas
    une donnée critique — même posture que `core.evenements.charger`)."""
    return _filtrer_points(lire_json(chemin))


def ajouter_point(historique: list[dict], point: dict) -> list[dict]:
    """Ajoute en fin de liste et tronque les plus anciens au-delà de MAX_POINTS."""
    return (list(historique) + [point])[-MAX_POINTS:]


def enregistrer_historique(chemin: str, historique: list[dict]) -> None:
    ecrire_json(chemin, historique[-MAX_POINTS:])


# Fenêtres proposées par le tableau de bord (brique 76) : (libellé, secondes).
# Choisir une fenêtre plus longue que ce que couvre l'historique local (sans
# collecteur, ~50 min) n'est pas une erreur — `filtrer_historique_recent` rend
# alors simplement tout ce qu'il y a, sans message particulier.
FENETRES_HISTORIQUE = (
    ("1 h", 3600),
    ("12 h", 12 * 3600),
    ("1 j", 24 * 3600),
    ("3 j", 3 * 24 * 3600),
)


def filtrer_historique_recent(historique: list[dict], secondes: int) -> list[dict]:
    """Ne garde que les points des `secondes` dernières secondes avant le
    DERNIER horodatage de l'historique (pas « maintenant ») : après une
    coupure, le dernier point peut dater d'hier — filtrer par rapport à
    l'heure actuelle du PC ferait alors disparaître tout l'historique reçu.
    Un horodatage illisible ne fait pas tomber le point (même tolérance que
    `_filtrer_points`) : il est gardé tel quel plutôt que rendre une liste
    trouée sans raison."""
    if not historique or secondes <= 0:
        return list(historique)
    try:
        dernier = datetime.strptime(historique[-1]["horodatage"], FORMAT_HORODATAGE)
    except (KeyError, TypeError, ValueError):
        return list(historique)
    seuil = dernier.timestamp() - secondes
    resultat = []
    for point in historique:
        try:
            instant = datetime.strptime(point["horodatage"], FORMAT_HORODATAGE)
        except (KeyError, TypeError, ValueError):
            resultat.append(point)
            continue
        if instant.timestamp() >= seuil:
            resultat.append(point)
    return resultat


def parser_fichier_historique_serveur(texte: str) -> tuple[list[dict], dict]:
    """Le fichier écrit par le collecteur optionnel (brique 75) :
    `{"points": [...], "dernier": {...}}`. Tolérant comme `parser_snapshot` —
    jamais d'exception, `([], {})` si le JSON est absent/corrompu/d'une forme
    inattendue (fichier pas encore écrit par le conteneur, coupure réseau…)."""
    try:
        donnees = json.loads(texte)
    except (TypeError, ValueError):
        return [], {}
    if not isinstance(donnees, dict):
        return [], {}
    points = _filtrer_points(donnees.get("points"), MAX_POINTS_SERVEUR)
    dernier = donnees.get("dernier")
    return points, (dernier if isinstance(dernier, dict) else {})
