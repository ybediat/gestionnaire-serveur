"""core/glances.py — supervision avancée via l'API REST de Glances (marge dashboard).

Pur et testable (aucun Qt), sur le modèle de `core/apt.py`/`core/diagnostic.py`.

Glances n'est PAS un prérequis de l'appli : ce module ne fait rien tant qu'un
conteneur Glances n'est pas détecté parmi ceux déjà listés par le tableau de
bord (`docker ps`, brique 01) — aucune commande dédiée à la détection, donc
aucun coût quand il est absent.

Une fois détecté, une seule commande groupée ramène les plugins utiles en un
aller-retour SSH, sous `/api/5` (Glances 5 uniquement depuis le 08/12/2026 :
l'image `latest` y est passée le 05/12/2026, et l'API 4 n'est plus lue), sur le modèle déjà établi par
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

import bisect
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


def etat_collecteur(containers) -> str:
    """État du collecteur d'après `docker ps -a` : "marche", "arret" ou "" (absent).

    Sert l'interrupteur « Garder l'historique sur le serveur » : contrairement
    à `detecter_collecteur`, un collecteur ARRÊTÉ compte (on peut le relancer).
    """
    for conteneur in containers:
        if getattr(conteneur, "name", "") == NOM_CONTENEUR_COLLECTEUR:
            return "marche" if getattr(conteneur, "running", False) else "arret"
    return ""


def commande_interrupteur_collecteur(activer: bool) -> str:
    """`docker start`/`docker stop` du seul collecteur (Glances n'est pas touché).

    Un arrêt manuel tient après un redémarrage du serveur (`restart:
    unless-stopped`). Seul un `docker compose up` sur la stack Glances
    (Dockge, étape du parcours rejouée) le rallume — l'interrupteur, relu à
    chaque rafraîchissement, le montre alors repassé sur « activé ».
    """
    return f"docker {'start' if activer else 'stop'} {NOM_CONTENEUR_COLLECTEUR}"


# ============================================================================
#                          CONSTRUCTEUR DE COMMANDE
# ============================================================================
# Plugins lus : seulement ceux qu'on affiche. Pas `/all` : il sérialise aussi
# les conteneurs, les systèmes de fichiers… (plusieurs secondes sur un serveur
# chargé) pour rien. Les processus se limitent aux 10 premiers (`top/10`).
PLUGINS_UTILES = ("load", "mem", "memswap", "network", "diskio", "sensors")

# Script lancé DANS le conteneur Glances (`python3` y est forcément) : rend un
# seul objet JSON {"load": …, "mem": …, "processlist": […]}. Sans la charge
# (Glances injoignable), il échoue : code non nul, l'appli garde le dernier
# instantané connu.
_SCRIPT_SNAPSHOT = f"""\
import json, urllib.request as u
b = "http://127.0.0.1:61208/api/5/"
g = lambda p: json.loads(u.urlopen(b + p, timeout=5).read().decode())
r = {{"load": g("load")}}
for p in {PLUGINS_UTILES[1:]!r}:
    try:
        r[p] = g(p)
    except Exception:
        pass
try:
    r["processlist"] = g("processlist/top/10")
except Exception:
    pass
print(json.dumps(r))
"""


def build_snapshot_cmd(conteneur: str) -> str:
    """Un seul aller-retour SSH : les plugins utiles de Glances, via `docker exec`."""
    return f"docker exec {shlex.quote(conteneur)} python3 -c {shlex.quote(_SCRIPT_SNAPSHOT)}"


# ---------------------------------------------------------------------------
#  Historique gardé EN MÉMOIRE par Glances 5 (sans collecteur)
# ---------------------------------------------------------------------------
# Glances 5 garde ses 1 200 derniers relevés, perdus s'il redémarre : ~3 h 20
# avec le `-t 10` du parcours (~40 min avec les 2 s par défaut de Glances). Lu UNE fois à la connexion quand le
# collecteur est absent ou coupé : les courbes ne partent plus de zéro.
# Champs historisés (vérifié dans le code de Glances 5.0.0) : load (min1/5/15),
# mem.percent, memswap.percent, network bytes_recv/bytes_sent et diskio
# read_bytes/write_bytes (débits par seconde, par interface / par disque).
# PAS la température : sa courbe se remplit en direct, comme avant.
PLUGINS_HISTORIQUE = ("load", "mem", "memswap", "network", "diskio")

_SCRIPT_HISTORIQUE_GLANCES = f"""\
import json, urllib.request as u
b = "http://127.0.0.1:61208/api/5/"
g = lambda p: json.loads(u.urlopen(b + p, timeout=10).read().decode())
r = {{"historique": {{}}, "load": g("load")}}
try:
    r["memswap"] = g("memswap")
except Exception:
    pass
for p in {PLUGINS_HISTORIQUE!r}:
    try:
        r["historique"][p] = g(p + "/history")
    except Exception:
        pass
print(json.dumps(r))
"""


def build_historique_glances_cmd(conteneur: str) -> str:
    """Lit l'historique en mémoire de Glances 5 (un seul aller-retour SSH).

    Ajoute la charge et le swap du moment : le nombre de cœurs (pour la
    charge en %) et la taille du swap (pas de swap → pas de courbe) ne sont
    pas dans l'historique.
    """
    return (
        f"docker exec {shlex.quote(conteneur)} "
        f"python3 -c {shlex.quote(_SCRIPT_HISTORIQUE_GLANCES)}"
    )


# Regroupement par 10 s, la cadence des relevés en direct de ce mode (pas
# celle du collecteur, qui est un autre mode). Raison : sans collecteur,
# l'appli garde au plus `MAX_POINTS` (300) points, réécrits dans un fichier du
# PC à chaque rafraîchissement : seuls les 300 derniers regroupements
# (~50 min) sont gardés, comme en direct. Un Glances resté à 2 s (relevés
# bruts toutes les 2 s) est ramené à la même cadence.
PAS_HISTORIQUE_GLANCES = 10


def _colonnes(historique) -> tuple[list[float], dict]:
    """`{"timestamps": [...], "series": {...}}` → (instants, séries), tolérant."""
    if not isinstance(historique, dict):
        return [], {}
    instants = [_nombre(t, -1.0) for t in historique.get("timestamps") or []]
    series = historique.get("series")
    return instants, (series if isinstance(series, dict) else {})


def _valeur(serie, index: int) -> float | None:
    """Valeur numérique de `serie[index]`, None si absente ou illisible."""
    if not isinstance(serie, list) or index >= len(serie):
        return None
    valeur = serie[index]
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
        return None
    return float(valeur)


def _par_tranche(instants: list[float], valeur_a, pas: int) -> dict[int, float]:
    """Moyenne par tranche de `pas` secondes : {début de tranche: moyenne}."""
    sommes: dict[int, list[float]] = {}
    for index, instant in enumerate(instants):
        if instant < 0:
            continue
        valeur = valeur_a(index)
        if valeur is None:
            continue
        sommes.setdefault(int(instant // pas) * pas, []).append(valeur)
    return {tranche: sum(v) / len(v) for tranche, v in sommes.items()}


def _moyenne_glissante(tranches: dict[int, float], duree: int) -> dict[int, float]:
    """{tranche: valeur} → {tranche: moyenne des valeurs des `duree` secondes
    qui précèdent (tranche comprise)}. Les tranches manquantes ne comptent pas."""
    cles = sorted(tranches)
    resultat = {}
    debut = 0
    somme = 0.0
    for fin, cle in enumerate(cles):
        somme += tranches[cle]
        while cles[debut] <= cle - duree:
            somme -= tranches[cles[debut]]
            debut += 1
        resultat[cle] = somme / (fin - debut + 1)
    return resultat


def _somme_items(series: dict, champ: str, garder) -> tuple[list, callable]:
    """Pour un plugin « collection » : somme, à chaque relevé, du `champ` des
    éléments retenus par `garder` (mêmes filtres anti-doublons que les totaux)."""
    par_item = series.get(champ)
    if not isinstance(par_item, dict):
        return [], lambda _i: None
    noms = [n for n in par_item if garder(str(n))]
    if not noms:
        noms = [n for n in par_item if not str(n).lower().startswith(("lo", "loop"))]

    def valeur_a(index: int) -> float | None:
        valeurs = [_valeur(par_item[n], index) for n in noms]
        valeurs = [v for v in valeurs if v is not None]
        return sum(valeurs) if valeurs else None

    return noms, valeur_a


def points_depuis_historique_glances(texte: str, pas: int = PAS_HISTORIQUE_GLANCES) -> list[dict]:
    """Sortie de `build_historique_glances_cmd` → points au format de l'historique.

    Les relevés (toutes les 10 s, ou 2 s sur un Glances non réglé) sont regroupés par tranches de `pas`
    secondes et moyennés. Une mesure absente d'une tranche n'y crée pas de
    clé (pas de faux zéro) ; la température n'est jamais présente. Jamais
    d'exception : sortie illisible → liste vide.
    """
    try:
        donnees = json.loads(texte or "")
    except (TypeError, ValueError):
        return []
    if not isinstance(donnees, dict) or not isinstance(donnees.get("historique"), dict):
        return []
    historique = donnees["historique"]
    load = donnees.get("load") if isinstance(donnees.get("load"), dict) else {}
    coeurs = int(_nombre(load.get("cpucore")))
    memswap = donnees.get("memswap") if isinstance(donnees.get("memswap"), dict) else {}
    swap_present = _nombre(memswap.get("total")) > 0

    mesures: dict[str, dict[int, float]] = {}

    instants, series = _colonnes(historique.get("load"))
    if isinstance(series.get("min5"), list):
        mesures["charge_min5"] = _par_tranche(instants, lambda i: _valeur(series.get("min5"), i), pas)
    else:
        # Glances 5 n'historise PAS `min5`, seulement `min1` et `min15`
        # (constaté le 13/12/2026 sur le serveur de Yannis : sans `min5`,
        # aucun point importé n'avait de charge et la courbe restait à 0).
        # La charge 5 min est estimée par la moyenne de `min1` sur les 5
        # minutes qui précèdent chaque tranche : même ordre de grandeur que
        # le `min5` des relevés en direct, sans saut à la jonction.
        mesures["charge_min5"] = _moyenne_glissante(
            _par_tranche(instants, lambda i: _valeur(series.get("min1"), i), pas), 300
        )
    instants, series = _colonnes(historique.get("mem"))
    mesures["memoire_pct"] = _par_tranche(instants, lambda i: _valeur(series.get("percent"), i), pas)
    if swap_present:
        instants, series = _colonnes(historique.get("memswap"))
        mesures["swap_pct"] = _par_tranche(instants, lambda i: _valeur(series.get("percent"), i), pas)
    instants, series = _colonnes(historique.get("network"))
    for champ, cle in (("bytes_recv", "reseau_rx_kbps"), ("bytes_sent", "reseau_tx_kbps")):
        _noms, valeur_a = _somme_items(series, champ, interface_physique)
        mesures[cle] = {t: v / 1024 for t, v in _par_tranche(instants, valeur_a, pas).items()}
    instants, series = _colonnes(historique.get("diskio"))
    for champ, cle in (("read_bytes", "disque_lecture_kbps"), ("write_bytes", "disque_ecriture_kbps")):
        _noms, valeur_a = _somme_items(series, champ, disque_entier)
        mesures[cle] = {t: v / 1024 for t, v in _par_tranche(instants, valeur_a, pas).items()}

    tranches = sorted({t for valeurs in mesures.values() for t in valeurs})
    points = []
    for tranche in tranches:
        point = {"horodatage": datetime.fromtimestamp(tranche).strftime(FORMAT_HORODATAGE)}
        for cle, valeurs in mesures.items():
            if tranche in valeurs:
                point[cle] = round(valeurs[tranche], 2)
        if "charge_min5" in point:
            point["charge_pct"] = round(point["charge_min5"] / coeurs * 100, 1) if coeurs else 0.0
        points.append(point)
    return points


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
    # Mémoire vive et swap utilisés, en % (plugins `mem` et `memswap`).
    # None = valeur absente ; swap None aussi quand le serveur n'a pas de swap
    # (total nul) : on n'invente pas une courbe plate à 0 % qui ferait croire
    # à un swap présent mais inutilisé.
    memoire_pct: float | None = None
    swap_pct: float | None = None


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


def _liste(donnees) -> list:
    """Éléments d'un plugin « collection » de Glances 5.

    `/api/5/network` (comme diskio, sensors, processlist) rend une enveloppe
    `{"data": [...], "_levels": …, "_key": …}`, pas une liste nue comme
    l'API 4 ; seul `…/top/<n>` rend une liste nue. Accepte les deux formes.
    """
    if isinstance(donnees, dict):
        donnees = donnees.get("data")
    return donnees if isinstance(donnees, list) else []


def _debit_kbps(item: dict, cle_octets: str) -> float:
    """Octets/s → Ko/s. Glances 5 donne directement le débit par seconde dans
    `<cle>` (le compteur cumulé, lui, est dans `<cle>_cumul`)."""
    return _nombre(item.get(cle_octets)) / 1024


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
    donnees = _liste(donnees)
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
    donnees = _liste(donnees)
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
    donnees = _liste(donnees)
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
    donnees = _liste(donnees)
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


def _parser_pourcentage(donnees, exiger_total: bool = False) -> float | None:
    """Champ `percent` d'un plugin mémoire de Glances (`mem` ou `memswap`).

    Glances calcule `percent` comme (total − disponible) / total : la même
    lecture que la colonne « utilisée » de `free`, qui nourrit la tuile Mémoire.
    `exiger_total` : pour le swap, un total nul veut dire « pas de swap » → None.
    Valeur hors de [0, 100] ou illisible → None plutôt qu'un point absurde.
    """
    if not isinstance(donnees, dict):
        return None
    if exiger_total and _nombre(donnees.get("total")) <= 0:
        return None
    valeur = _nombre(donnees.get("percent"), defaut=-1.0)
    if not 0.0 <= valeur <= 100.0:
        return None
    return valeur


def parser_snapshot(texte: str) -> GlancesSnapshot:
    """Sortie de `build_snapshot_cmd` (plugins de `/api/5`) → `GlancesSnapshot`. Jamais d'exception :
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
        memoire_pct=_parser_pourcentage(donnees.get("mem")),
        swap_pct=_parser_pourcentage(donnees.get("memswap"), exiger_total=True),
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


# Interfaces qui recomptent un trafic déjà passé par la carte physique (ponts et
# paires Docker, VPN) : les additionner gonflait le débit affiché. Même liste
# que `PREFIXES_RESEAU_IGNORES` du collecteur (`parcours/docker_apps.py`).
PREFIXES_RESEAU_IGNORES = (
    "lo", "veth", "docker", "br-", "virbr", "tun", "tap", "wg", "tailscale",
    "ifb", "dummy", "sit", "ip6tnl",
)


def interface_physique(nom: str) -> bool:
    """Vrai pour une interface qui porte le trafic réel (eth0, enp3s0, wlan0…)."""
    return not (nom or "").strip().lower().startswith(PREFIXES_RESEAU_IGNORES)


def disque_entier(nom: str) -> bool:
    """Vrai pour un disque entier (sda, vdb, nvme0n1, mmcblk0).

    Une partition (sda1, nvme0n1p2) ou un volume chiffré (dm-0) recompterait
    les mêmes octets que le disque qui le porte. Même règle que le collecteur.
    """
    nom = (nom or "").strip().lower()
    for prefixe in ("sd", "vd", "xvd", "hd"):
        if nom.startswith(prefixe) and nom[len(prefixe):].isalpha():
            return True
    if nom.startswith("nvme"):
        return "n" in nom[4:] and "p" not in nom[4:]
    if nom.startswith("mmcblk"):
        return nom[6:].isdigit()
    return False


def _retenus(elements: list, garder) -> list:
    """Les éléments retenus par `garder` ; si AUCUN ne l'est (noms inattendus),
    tous sauf boucle locale / loop — mieux vaut un total un peu large que zéro."""
    choisis = [e for e in elements if garder(e.nom)]
    if choisis:
        return choisis
    return [e for e in elements if not (e.nom or "").lower().startswith(("lo", "loop"))]


def total_reseau_kbps(reseau: list) -> tuple[float, float]:
    """(rx, tx) cumulés sur les interfaces physiques (voir `interface_physique`)."""
    retenues = _retenus(reseau, interface_physique)
    return (
        sum(i.rx_kbps for i in retenues),
        sum(i.tx_kbps for i in retenues),
    )


def total_diskio_kbps(disques: list) -> tuple[float, float]:
    """(lecture, écriture) cumulées sur les disques entiers (voir `disque_entier`)."""
    retenus = _retenus(disques, disque_entier)
    return (
        sum(d.lecture_kbps for d in retenus),
        sum(d.ecriture_kbps for d in retenus),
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

    `memoire_pct`/`swap_pct` (08/12/2026) : posés SEULEMENT quand la valeur
    est connue (pas de swap → pas de clé). Les anciens points n'en ont pas :
    la courbe « Mémoire vive » commence simplement au premier point qui en a
    (`points_avec`), sans faux zéro.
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
        **({"memoire_pct": snapshot.memoire_pct} if snapshot.memoire_pct is not None else {}),
        **({"swap_pct": snapshot.swap_pct} if snapshot.swap_pct is not None else {}),
    }


def points_avec(historique: list[dict], cle: str) -> list[dict]:
    """Les points qui portent une valeur numérique pour `cle`.

    Sert aux mesures ajoutées après coup (mémoire, swap) : un historique écrit
    par un ancien collecteur n'en a pas, et compter ces points pour 0 tracerait
    une chute à 0 % qui n'a jamais eu lieu.
    """
    return [
        p for p in historique
        if isinstance(p.get(cle), (int, float)) and not isinstance(p.get(cle), bool)
    ]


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


# ---------------------------------------------------------------------------
#  Fichiers du collecteur sur le serveur
# ---------------------------------------------------------------------------
# Depuis le 08/12/2026 : `historique.jsonl` (un point par ligne, AJOUTÉ à chaque
# tour) + `dernier.json` (processus du moment). Avant : un seul
# `historique.json` réécrit en entier toutes les 20 s. Un serveur dont le
# collecteur n'a pas encore été remis à jour garde l'ancien fichier : la
# commande de lecture sait lire les deux.
# Repère de format en tête de sortie, puis la ligne « dernier », puis les points.
REPERE_JSONL = "#jsonl"
# Lecture incrémentale : les N dernières lignes suffisent entre deux
# rafraîchissements (un point toutes les 20 s, rafraîchissement ~10 s) ; 30
# lignes couvrent 10 minutes de retard. Au-delà, `fusionner_points` le voit et
# l'appelant relit tout.
LIGNES_INCREMENT = 30


def commande_lecture_historique_serveur(dossier: str, complet: bool) -> str:
    """Commande qui lit l'historique du collecteur (nouveau format, sinon l'ancien).

    `complet=True` : les 3 derniers jours seulement (`tail -n MAX_POINTS_SERVEUR`,
    ~3,5 Mo) — le collecteur ne compacte qu'une fois par jour, son fichier peut
    donc contenir jusqu'à 4 jours. `complet=False` : seulement les
    `LIGNES_INCREMENT` derniers points (~8 Ko) — c'est ce qui se relit à chaque
    rafraîchissement, une fois l'historique complet chargé.
    """
    d = shlex.quote(dossier.rstrip("/"))
    lecture = f"tail -n {MAX_POINTS_SERVEUR if complet else LIGNES_INCREMENT}"
    return (
        f"if [ -f {d}/historique.jsonl ]; then "
        f"echo {shlex.quote(REPERE_JSONL)}; cat {d}/dernier.json 2>/dev/null; echo; "
        f"{lecture} {d}/historique.jsonl; "
        f"else cat {d}/historique.json; fi"
    )


def fusionner_points(existants: list[dict], nouveaux: list[dict],
                     max_points: int = MAX_POINTS_SERVEUR) -> tuple[list[dict], bool]:
    """Ajoute à `existants` les points de `nouveaux` plus récents que le dernier connu.

    Rend `(historique, trou)`. `trou` = vrai quand le plus ancien des nouveaux
    points est déjà postérieur au dernier connu ET qu'aucun ne le recoupe :
    des points ont pu être manqués entre les deux (appli longtemps en veille,
    rafraîchissement raté) → l'appelant relit le fichier complet.
    Les horodatages sont au format fixe `FORMAT_HORODATAGE` : la comparaison
    de texte suit l'ordre chronologique.
    """
    if not existants:
        return _filtrer_points(nouveaux, max_points), False
    dernier = str(existants[-1].get("horodatage", ""))
    horodatages = [str(p.get("horodatage", "")) for p in nouveaux]
    trou = bool(nouveaux) and len(nouveaux) >= LIGNES_INCREMENT and min(horodatages) > dernier
    ajout = [p for p, h in zip(nouveaux, horodatages) if h > dernier]
    return (list(existants) + ajout)[-max_points:], trou


def inserer_historique_glances(existants: list[dict], importes: list[dict],
                               max_points: int = MAX_POINTS) -> list[dict]:
    """Glisse l'historique lu dans Glances parmi les points déjà connus.

    Sur la période couverte par `importes`, ce sont eux qui font foi (les
    points locaux de cette période, s'il y en a, sont écartés : pas de
    doublons) ; avant et après, les points existants sont gardés. Résultat
    trié par horodatage (format fixe : l'ordre du texte suit le temps).
    """
    if not importes:
        return list(existants)[-max_points:]
    debut = min(str(p.get("horodatage", "")) for p in importes)
    fin = max(str(p.get("horodatage", "")) for p in importes)
    gardes = [
        p for p in existants
        if not (debut <= str(p.get("horodatage", "")) <= fin)
    ]
    fusion = sorted(gardes + list(importes), key=lambda p: str(p.get("horodatage", "")))
    return fusion[-max_points:]


# Écart entre deux relevés en direct au-delà duquel des relevés ont été
# manqués (page masquée, fenêtre en arrière-plan, PC en veille) : l'appli
# relit alors la mémoire de Glances pour boucher le trou.
ECART_RELEVES_MANQUES = 60


def releves_manques(historique: list[dict], maintenant: datetime,
                    seuil: int = ECART_RELEVES_MANQUES) -> bool:
    """Vrai si le dernier point connu date de plus de `seuil` secondes avant
    `maintenant`. Historique vide ou horodatage illisible → faux (la lecture
    de Glances à la connexion s'en charge déjà)."""
    if not historique:
        return False
    try:
        dernier = datetime.strptime(str(historique[-1].get("horodatage", "")), FORMAT_HORODATAGE)
    except ValueError:
        return False
    return (maintenant - dernier).total_seconds() > seuil


def combler_trous(existants: list[dict], importes: list[dict],
                  ecart_min: int = ECART_RELEVES_MANQUES,
                  marge: int = PAS_HISTORIQUE_GLANCES,
                  max_points: int = MAX_POINTS) -> list[dict]:
    """Ajoute aux points connus les points lus dans Glances qui tombent dans
    un TROU, sans jamais remplacer un point existant.

    À la différence de `inserer_historique_glances` (première lecture, où
    Glances fait foi), on garde ici les relevés en direct : ce sont les seuls
    à porter la température. Un point importé est retenu s'il tombe :
    - avant le premier point connu, ou après le dernier (à plus de `marge` s) ;
    - entre deux points connus séparés de plus de `ecart_min` s, à plus de
      `marge` s de chacun.
    Résultat trié par horodatage (format fixe : l'ordre du texte suit le temps).
    """
    def instant(point: dict) -> float | None:
        try:
            return datetime.strptime(str(point.get("horodatage", "")), FORMAT_HORODATAGE).timestamp()
        except ValueError:
            return None

    connus = sorted(t for t in (instant(p) for p in existants) if t is not None)
    if not connus:
        return inserer_historique_glances(existants, importes, max_points)
    ajouts = []
    for point in importes:
        t = instant(point)
        if t is None:
            continue
        rang = bisect.bisect_left(connus, t)
        avant = connus[rang - 1] if rang > 0 else None
        apres = connus[rang] if rang < len(connus) else None
        if avant is not None and t - avant <= marge:
            continue
        if apres is not None and apres - t <= marge:
            continue
        if avant is not None and apres is not None and apres - avant <= ecart_min:
            continue
        ajouts.append(point)
    fusion = sorted(list(existants) + ajouts, key=lambda p: str(p.get("horodatage", "")))
    return fusion[-max_points:]


def parser_fichier_historique_serveur(texte: str) -> tuple[list[dict], dict]:
    """Le fichier écrit par le collecteur optionnel (brique 75) :
    `{"points": [...], "dernier": {...}}`. Tolérant comme `parser_snapshot` —
    jamais d'exception, `([], {})` si le JSON est absent/corrompu/d'une forme
    inattendue (fichier pas encore écrit par le conteneur, coupure réseau…).

    Lit aussi la sortie de `commande_lecture_historique_serveur` au nouveau
    format (repère `#jsonl`, ligne « dernier », puis un point par ligne) ; une
    ligne illisible (coupée par un arrêt brutal du collecteur) est sautée."""
    texte = texte or ""
    if texte.lstrip().startswith(REPERE_JSONL):
        lignes = texte.lstrip().splitlines()[1:]
        dernier: dict = {}
        points: list[dict] = []
        for index, ligne in enumerate(lignes):
            ligne = ligne.strip()
            if not ligne:
                continue
            try:
                objet = json.loads(ligne)
            except ValueError:
                continue
            if not isinstance(objet, dict):
                continue
            if index == 0 and "processus" in objet:
                dernier = objet
            else:
                points.append(objet)
        return _filtrer_points(points, MAX_POINTS_SERVEUR), dernier
    try:
        donnees = json.loads(texte)
    except (TypeError, ValueError):
        return [], {}
    if not isinstance(donnees, dict):
        return [], {}
    points = _filtrer_points(donnees.get("points"), MAX_POINTS_SERVEUR)
    dernier = donnees.get("dernier")
    return points, (dernier if isinstance(dernier, dict) else {})


# ============================================================================
#          DÉBIT RÉSEAU DU SERVEUR (sans Glances : `/proc/net/dev`)
# ============================================================================
# Glances tourne dans son propre réseau Docker : il ne voit que les interfaces
# de SON conteneur (constaté le 08/12/2026 sur le vrai serveur). Les compteurs
# du serveur lui-même se lisent directement par SSH, sans sudo. `/proc/uptime`
# d'abord : son horloge (secondes depuis le démarrage) date la lecture côté
# serveur, donc le débit ne dépend pas de la lenteur de la liaison SSH.
CMD_RESEAU_HOTE = "cat /proc/uptime /proc/net/dev"


@dataclass
class LectureReseau:
    instant: float                       # secondes depuis le démarrage du serveur
    compteurs: dict                      # {interface: (octets reçus, octets envoyés)}


def parser_reseau_hote(texte: str) -> LectureReseau | None:
    """Sortie de `CMD_RESEAU_HOTE` → lecture datée, ou None si illisible.

    Format de `/proc/net/dev` : deux lignes d'en-tête, puis
    `  nom: reçus paquets … (8 colonnes) envoyés …` — les octets reçus sont
    la 1re colonne après « : », les octets envoyés la 9e.
    """
    lignes = (texte or "").splitlines()
    if not lignes:
        return None
    try:
        instant = float(lignes[0].split()[0])
    except (IndexError, ValueError):
        return None
    compteurs: dict[str, tuple[int, int]] = {}
    for ligne in lignes[1:]:
        if ":" not in ligne:
            continue
        nom, _, reste = ligne.partition(":")
        colonnes = reste.split()
        if len(colonnes) < 9:
            continue
        try:
            compteurs[nom.strip()] = (int(colonnes[0]), int(colonnes[8]))
        except ValueError:
            continue
    return LectureReseau(instant, compteurs) if compteurs else None


def debit_reseau_hote(avant: LectureReseau | None,
                      apres: LectureReseau | None) -> tuple[float, float] | None:
    """(reçu, envoyé) en Ko/s entre deux lectures, sur les interfaces physiques.

    None quand il n'y a pas de quoi calculer : première lecture, serveur
    redémarré entre-temps (horloge qui recule), ou aucun écart de temps. Une
    interface dont le compteur recule (remise à zéro) ou qui vient d'apparaître
    est simplement ignorée pour cet intervalle.
    """
    if avant is None or apres is None:
        return None
    duree = apres.instant - avant.instant
    if duree <= 0:
        return None
    noms = [n for n in apres.compteurs if interface_physique(n)]
    if not noms:  # noms inattendus : mieux vaut tout compter que rien
        noms = [n for n in apres.compteurs if not n.lower().startswith("lo")]
    recu = envoye = 0.0
    for nom in noms:
        if nom not in avant.compteurs:
            continue
        (r0, e0), (r1, e1) = avant.compteurs[nom], apres.compteurs[nom]
        if r1 < r0 or e1 < e0:
            continue
        recu += (r1 - r0) / duree
        envoye += (e1 - e0) / duree
    return recu / 1024, envoye / 1024


# Noms des capteurs de température tels que Linux les donne → libellés lisibles.
# Clés normalisées (minuscules, espaces réduits) ; préfixes testés dans l'ordre.
_LIBELLES_CAPTEURS = (
    ("composite", "SSD (NVMe)"),
    ("nvme", "SSD (NVMe)"),
    ("package id", "Processeur"),
    ("core (mean)", "Processeur (moyenne des cœurs)"),
    ("core ", "Cœur du processeur"),
    ("tctl", "Processeur"),
    ("tdie", "Processeur"),
    ("cpu", "Processeur"),
    ("sensor (mean)", "Capteurs (moyenne)"),
    ("acpitz", "Carte mère"),
    ("pch_", "Chipset"),
)


def libelle_capteur(label: str) -> str:
    """Nom lisible d'un capteur (« Composite » → « SSD (NVMe) »), sinon tel quel."""
    brut = " ".join(str(label or "").split())
    cle = brut.casefold()
    for prefixe, libelle in _LIBELLES_CAPTEURS:
        if cle.startswith(prefixe):
            return libelle
    return brut
