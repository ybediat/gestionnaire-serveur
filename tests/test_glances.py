"""Tests de `core/glances.py` — supervision avancée (marge dashboard).

Logique pure, sans Qt : détection, construction de commande, parseurs de
l'API 5 de Glances, agrégats et historique borné.
"""
import json
import os

from core.glances import (
    Charge,
    ajouter_point,
    build_snapshot_cmd,
    capteur_temperature_max,
    charge_ratio,
    charger_historique,
    dernier_depuis_snapshot,
    detecter_collecteur,
    detecter_conteneur,
    enregistrer_historique,
    filtrer_historique_recent,
    formater_kbps,
    niveau_charge,
    niveau_temperature,
    parser_fichier_historique_serveur,
    parser_snapshot,
    point_depuis_snapshot,
    total_diskio_kbps,
    total_reseau_kbps,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(name: str) -> str:
    with open(os.path.join(_FIXTURES, name), "r", encoding="utf-8") as fh:
        return fh.read()


class _Conteneur:
    def __init__(self, name, image, running=True):
        self.name = name
        self.image = image
        self.running = running


# ------------------------------------------------------------------ détection
def test_detecter_conteneur_trouve_nicolargo_glances():
    containers = [
        _Conteneur("dockge", "louislam/dockge:1"),
        _Conteneur("glances", "nicolargo/glances:latest"),
    ]
    assert detecter_conteneur(containers) == "glances"


def test_detecter_conteneur_ne_confond_pas_avec_glance_sans_s():
    """glanceapp/glance (tableau de bord "Glance") n'a rien à voir avec Glances."""
    containers = [_Conteneur("glance", "glanceapp/glance:latest")]
    assert detecter_conteneur(containers) == ""


def test_detecter_conteneur_ignore_un_conteneur_arrete():
    containers = [_Conteneur("glances", "nicolargo/glances:latest", running=False)]
    assert detecter_conteneur(containers) == ""


def test_detecter_conteneur_absent():
    assert detecter_conteneur([]) == ""


def test_detecter_collecteur_trouve_par_nom_exact():
    containers = [
        _Conteneur("glances", "nicolargo/glances:latest"),
        _Conteneur("glances_historique", "python:3-alpine"),
    ]
    assert detecter_collecteur(containers) == "glances_historique"


def test_detecter_collecteur_ignore_un_conteneur_arrete():
    containers = [_Conteneur("glances_historique", "python:3-alpine", running=False)]
    assert detecter_collecteur(containers) == ""


def test_detecter_collecteur_absent():
    assert detecter_collecteur([]) == ""


# --------------------------------------------------------------- commande
def test_build_snapshot_cmd_quote_le_nom_du_conteneur():
    cmd = build_snapshot_cmd("glances; rm -rf /")
    assert "docker exec" in cmd
    # Glances 5 uniquement ; jamais `/all` (trop lourd).
    assert "61208/api/5/" in cmd
    assert "api/4" not in cmd and "/all" not in cmd
    # Un nom hostile est neutralisé par shlex.quote (argument unique, jamais
    # interprété par le shell) — et non injecté sans guillemets.
    assert "'glances; rm -rf /'" in cmd


# ------------------------------------------------------------------ parseur
def test_parser_snapshot_sur_la_fixture():
    snap = parser_snapshot(_fixture("glances_api_all.txt"))
    assert snap.ok
    assert snap.charge == Charge(min1=0.42, min5=0.58, min15=0.51, coeurs=4)
    # L'interface "lo" est exclue.
    assert [i.nom for i in snap.reseau] == ["eth0"]
    assert len(snap.disques_io) == 1
    assert len(snap.capteurs) == 2
    assert len(snap.processus) == 3
    # Trié par CPU décroissant.
    assert snap.processus[0].nom == "docker-proxy"


def test_parser_snapshot_texte_illisible_retombe_sur_vide():
    snap = parser_snapshot("pas du json")
    assert snap.ok is False
    assert snap.reseau == []


def test_parser_snapshot_ignore_une_cle_smart():
    """S.M.A.R.T. n'est plus lu à travers Glances (brique 79) : une clé `smart`
    présente dans la réponse ne casse rien et ne produit rien."""
    snap = parser_snapshot(
        '{"smart": [{"/dev/sda": {"health": "FAILING_NOW"}}]}'
    )
    assert snap.ok
    assert not hasattr(snap, "disques_smart")


# ------------------------------------------------------------------ agrégats
def test_charge_ratio_et_niveau():
    charge = Charge(min1=1.0, min5=2.0, min15=1.5, coeurs=4)
    assert charge_ratio(charge) == 0.5
    assert niveau_charge(0.5) == "ok"
    assert niveau_charge(0.8) == "warning"
    assert niveau_charge(1.2) == "danger"


def test_charge_ratio_sans_coeurs_connus():
    assert charge_ratio(Charge(coeurs=0)) == 0.0
    assert charge_ratio(None) == 0.0


def test_niveau_temperature():
    assert niveau_temperature(50) == "ok"
    assert niveau_temperature(75) == "warning"
    assert niveau_temperature(90) == "danger"


def test_capteur_temperature_max():
    snap = parser_snapshot(_fixture("glances_api_all.txt"))
    capteur = capteur_temperature_max(snap.capteurs)
    assert capteur.label == "CPU"
    assert capteur.valeur == 52.0


def test_totaux_reseau_et_diskio():
    snap = parser_snapshot(_fixture("glances_api_all.txt"))
    rx, tx = total_reseau_kbps(snap.reseau)
    assert rx > 0 and tx > 0
    lecture, ecriture = total_diskio_kbps(snap.disques_io)
    assert lecture > 0 and ecriture > 0


def test_formater_kbps():
    assert formater_kbps(0) == "0,0 Ko/s"
    assert formater_kbps(0.4) == "0,4 Ko/s"
    assert formater_kbps(512) == "512 Ko/s"
    assert formater_kbps(2048) == "2,0 Mo/s"
    assert formater_kbps(-5) == "0,0 Ko/s"  # jamais de négatif affiché


# ---------------------------------------------------------------- historique
def test_ajouter_point_tronque_au_dela_de_max_points():
    historique = [{"horodatage": str(i)} for i in range(5)]
    resultat = ajouter_point(historique, {"horodatage": "nouveau"})
    assert resultat[-1] == {"horodatage": "nouveau"}
    assert len(resultat) == 6


def test_charger_historique_fichier_absent(tmp_path):
    assert charger_historique(str(tmp_path / "absent.json")) == []


def test_charger_historique_fichier_existant(tmp_path):
    chemin = str(tmp_path / "historique.json")
    enregistrer_historique(chemin, [{"horodatage": "1"}, {"horodatage": "2"}])
    assert charger_historique(chemin) == [{"horodatage": "1"}, {"horodatage": "2"}]


def test_point_depuis_snapshot():
    snap = parser_snapshot(_fixture("glances_api_all.txt"))
    point = point_depuis_snapshot(snap, horodatage="2026-09-12T10:00:00")
    assert point["horodatage"] == "2026-09-12T10:00:00"
    assert point["charge_min5"] == 0.58
    assert point["charge_pct"] == 0.58 / 4 * 100
    assert point["reseau_rx_kbps"] > 0
    assert point["temperature_max"] == 52.0
    assert point["temperature_label"] == "CPU"


def test_dernier_depuis_snapshot():
    snap = parser_snapshot(_fixture("glances_api_all.txt"))
    dernier = dernier_depuis_snapshot(snap, horodatage="2026-09-12T10:00:00")
    assert dernier["horodatage"] == "2026-09-12T10:00:00"
    assert dernier["temperature_max"] == 52.0
    assert dernier["processus"][0]["nom"] == "docker-proxy"
    assert len(dernier["processus"]) <= 5
    assert "disques_smart" not in dernier


def test_parser_fichier_historique_serveur_ancien_format():
    """Un collecteur installé avant le 16/11/2026 écrit encore une clé
    `disques_smart` dans « dernier » : le fichier se lit sans erreur."""
    texte = (
        '{"points": [{"horodatage": "1", "charge_pct": 5.0}], '
        '"dernier": {"horodatage": "1", "processus": [], "disques_smart": []}}'
    )
    points, dernier = parser_fichier_historique_serveur(texte)
    assert len(points) == 1
    assert dernier["processus"] == []


# ---------------------------------------------- fichier du collecteur serveur
def test_parser_fichier_historique_serveur_valide():
    texte = (
        '{"points": [{"horodatage": "1", "charge_pct": 5.0}], '
        '"dernier": {"horodatage": "1", "processus": []}}'
    )
    points, dernier = parser_fichier_historique_serveur(texte)
    assert points == [{"horodatage": "1", "charge_pct": 5.0}]
    assert dernier == {"horodatage": "1", "processus": []}


def test_parser_fichier_historique_serveur_texte_illisible():
    assert parser_fichier_historique_serveur("pas du json") == ([], {})


def test_parser_fichier_historique_serveur_forme_inattendue():
    assert parser_fichier_historique_serveur("[1, 2, 3]") == ([], {})
    assert parser_fichier_historique_serveur('{"points": "pas une liste"}') == ([], {})
    assert parser_fichier_historique_serveur('{"points": [1, 2], "dernier": 5}') == ([], {})


# --------------------------------- fenêtre d'historique affichée (brique 76)
def _point(horodatage, **kwargs):
    return {"horodatage": horodatage, **kwargs}


def test_filtrer_historique_recent_garde_la_fenetre_avant_le_dernier_point():
    historique = [
        _point("2026-09-27T10:00:00"),
        _point("2026-09-27T10:30:00"),
        _point("2026-09-27T10:55:00"),
        _point("2026-09-27T11:00:00"),
    ]
    # Fenêtre d'1 h avant le DERNIER point (11:00) : 10:00 est pile à la
    # limite (incluse), tout le reste suit.
    resultat = filtrer_historique_recent(historique, 3600)
    assert [p["horodatage"] for p in resultat] == [
        "2026-09-27T10:00:00", "2026-09-27T10:30:00",
        "2026-09-27T10:55:00", "2026-09-27T11:00:00",
    ]


def test_filtrer_historique_recent_se_base_sur_le_dernier_point_pas_sur_maintenant():
    """Après une coupure, le dernier point peut dater d'hier — filtrer par
    rapport à l'heure du PC ferait disparaître tout l'historique reçu."""
    historique = [_point("2020-01-01T00:00:00"), _point("2020-01-01T00:00:10")]
    assert filtrer_historique_recent(historique, 3600) == historique


def test_filtrer_historique_recent_fenetre_plus_longue_que_les_donnees():
    """Pas d'erreur ni de message particulier : on rend tout ce qu'il y a."""
    historique = [_point("2026-09-27T10:00:00"), _point("2026-09-27T10:00:20")]
    assert filtrer_historique_recent(historique, 3 * 24 * 3600) == historique


def test_filtrer_historique_recent_liste_vide_ou_secondes_nulles():
    assert filtrer_historique_recent([], 3600) == []
    assert filtrer_historique_recent([_point("2026-09-27T10:00:00")], 0) == [
        _point("2026-09-27T10:00:00")
    ]


def test_filtrer_historique_recent_tolere_un_horodatage_illisible():
    historique = [{"horodatage": "n'importe quoi"}, _point("2026-09-27T10:00:00")]
    # Le dernier point est lisible : sert de référence ; l'illisible est
    # gardé (pas de trou silencieux) plutôt que rejeté sans raison.
    assert filtrer_historique_recent(historique, 60) == historique


# ------------------------------- mémoire, Glances 5, filtres (08/12/2026)
from core.glances import (  # noqa: E402
    commande_lecture_historique_serveur,
    disque_entier,
    fusionner_points,
    interface_physique,
    points_avec,
    LIGNES_INCREMENT,
    MAX_POINTS_SERVEUR,
)


def test_snapshot_lit_memoire_et_swap():
    snap = parser_snapshot(_fixture("glances_api_all.txt"))
    assert snap.memoire_pct == 38.5
    assert snap.swap_pct == 0.0
    point = point_depuis_snapshot(snap, horodatage="2026-12-08T10:00:00")
    assert point["memoire_pct"] == 38.5
    assert point["swap_pct"] == 0.0


def test_snapshot_sans_swap_ni_memoire_ne_pose_pas_de_cle():
    """Pas de swap (total nul) ou plugin absent : aucune clé, pas de faux 0 %."""
    snap = parser_snapshot('{"load": {"min5": 1, "cpucore": 2}, '
                           '"memswap": {"total": 0, "percent": 0}}')
    assert snap.memoire_pct is None and snap.swap_pct is None
    point = point_depuis_snapshot(snap, horodatage="2026-12-08T10:00:00")
    assert "memoire_pct" not in point and "swap_pct" not in point


def test_snapshot_memoire_hors_bornes_ignoree():
    snap = parser_snapshot('{"mem": {"percent": 250}}')
    assert snap.memoire_pct is None


def test_debit_glances_5_le_champ_est_deja_un_debit():
    """Glances 5 : `bytes_recv` est déjà en octets/s (le cumul est à part)."""
    texte = ('{"network": [{"interface_name": "eth0", "bytes_recv": 2048, '
             '"bytes_recv_cumul": 999999, "bytes_sent": 1024, "bytes_sent_cumul": 5}]}')
    snap = parser_snapshot(texte)
    assert snap.reseau[0].rx_kbps == 2.0
    assert snap.reseau[0].tx_kbps == 1.0


def test_interfaces_docker_et_vpn_exclues_du_total():
    texte = ('{"network": ['
             '{"interface_name": "eth0", "bytes_recv": 1024, "bytes_sent": 0},'
             '{"interface_name": "docker0", "bytes_recv": 1024, "bytes_sent": 0},'
             '{"interface_name": "veth12ab", "bytes_recv": 1024, "bytes_sent": 0},'
             '{"interface_name": "wg0", "bytes_recv": 1024, "bytes_sent": 0}]}')
    rx, _tx = total_reseau_kbps(parser_snapshot(texte).reseau)
    assert rx == 1.0


def test_partitions_et_volumes_chiffres_exclus_du_total():
    """sda + sda2 + dm-0 portent les MÊMES octets : seul le disque entier compte."""
    texte = ('{"diskio": ['
             '{"disk_name": "sda", "read_bytes": 1024, "write_bytes": 0},'
             '{"disk_name": "sda2", "read_bytes": 1024, "write_bytes": 0},'
             '{"disk_name": "dm-0", "read_bytes": 1024, "write_bytes": 0}]}')
    lecture, _ecriture = total_diskio_kbps(parser_snapshot(texte).disques_io)
    assert lecture == 1.0


def test_noms_inattendus_tout_compter_plutot_que_rien():
    texte = '{"diskio": [{"disk_name": "zz9", "read_bytes": 2048}]}'
    lecture, _ = total_diskio_kbps(parser_snapshot(texte).disques_io)
    assert lecture == 2.0


def test_disque_entier():
    for nom in ("sda", "SDB", "vda", "nvme0n1", "mmcblk0"):
        assert disque_entier(nom), nom
    for nom in ("sda1", "nvme0n1p2", "mmcblk0p1", "dm-0", "loop3", ""):
        assert not disque_entier(nom), nom


def test_interface_physique():
    assert interface_physique("enp3s0") and interface_physique("eth0")
    assert not interface_physique("br-1234") and not interface_physique("lo")


def test_points_avec_ignore_les_anciens_points():
    historique = [{"horodatage": "a"}, {"horodatage": "b", "memoire_pct": 40.0},
                  {"horodatage": "c", "memoire_pct": True}]
    assert points_avec(historique, "memoire_pct") == [{"horodatage": "b", "memoire_pct": 40.0}]


def test_commande_lecture_historique_complete_et_incrementale():
    complete = commande_lecture_historique_serveur("/opt/stacks/glances/historique/", True)
    increment = commande_lecture_historique_serveur("/opt/stacks/glances/historique", False)
    # Lecture complète bornée à 3 jours : le fichier peut en contenir 4 avant compactage.
    assert f"tail -n {MAX_POINTS_SERVEUR} /opt/stacks/glances/historique/historique.jsonl" in complete
    assert f"tail -n {LIGNES_INCREMENT} /opt/stacks/glances/historique/historique.jsonl" in increment
    # Repère protégé : sans guillemets, `#` ouvrirait un commentaire shell.
    assert "echo '#jsonl'" in increment
    # Repli sur l'ancien fichier d'un collecteur pas encore remis à jour.
    assert "else cat /opt/stacks/glances/historique/historique.json; fi" in increment


def test_commande_lecture_historique_dossier_hostile_quote():
    cmd = commande_lecture_historique_serveur("/srv/a b;rm", True)
    assert "'/srv/a b;rm'/historique.jsonl" in cmd


def test_parser_historique_format_ligne_par_ligne():
    points, dernier = parser_fichier_historique_serveur(
        _fixture("glances_historique_serveur_jsonl.txt")
    )
    assert len(points) == 4
    assert dernier["processus"][0]["nom"] == "docker-proxy"
    assert "memoire_pct" not in points[0]
    assert points[-1]["memoire_pct"] == 39.1


def test_parser_historique_ligne_coupee_et_dernier_absent():
    texte = '#jsonl\n\n{"horodatage": "1", "charge_pct": 5}\n{"horodatage": "2", "cha\n'
    points, dernier = parser_fichier_historique_serveur(texte)
    assert points == [{"horodatage": "1", "charge_pct": 5}]
    assert dernier == {}


def test_fusionner_points_ajoute_seulement_les_nouveaux():
    existants = [_point("2026-12-08T10:00:00"), _point("2026-12-08T10:00:20")]
    nouveaux = [_point("2026-12-08T10:00:20"), _point("2026-12-08T10:00:40")]
    fusion, trou = fusionner_points(existants, nouveaux)
    assert [p["horodatage"] for p in fusion] == [
        "2026-12-08T10:00:00", "2026-12-08T10:00:20", "2026-12-08T10:00:40"]
    assert not trou


def test_fusionner_points_signale_un_trou():
    """Toutes les lignes reçues sont postérieures au dernier point connu :
    des points ont pu être manqués entre les deux → relecture complète."""
    existants = [_point("2026-12-08T10:00:00")]
    nouveaux = [_point(f"2026-12-08T12:{i:02d}:00") for i in range(LIGNES_INCREMENT)]
    fusion, trou = fusionner_points(existants, nouveaux)
    assert trou
    assert len(fusion) == 1 + LIGNES_INCREMENT


def test_fusionner_points_borne_la_taille():
    existants = [_point(f"2026-12-08T10:00:{i:02d}") for i in range(5)]
    nouveaux = [_point("2026-12-08T10:01:00")]
    fusion, _ = fusionner_points(existants, nouveaux, max_points=3)
    assert len(fusion) == 3 and fusion[-1]["horodatage"] == "2026-12-08T10:01:00"


# ------------------- interrupteur + historique en mémoire de Glances 5 (08/12/2026)
from core.glances import (  # noqa: E402
    build_historique_glances_cmd,
    commande_interrupteur_collecteur,
    etat_collecteur,
    inserer_historique_glances,
    points_depuis_historique_glances,
)


def test_etat_collecteur_compte_aussi_l_arret():
    assert etat_collecteur([_Conteneur("glances_historique", "python:3-alpine")]) == "marche"
    assert etat_collecteur([_Conteneur("glances_historique", "python:3-alpine", running=False)]) == "arret"
    assert etat_collecteur([_Conteneur("glances", "nicolargo/glances:latest")]) == ""


def test_commande_interrupteur_ne_touche_que_le_collecteur():
    assert commande_interrupteur_collecteur(False) == "docker stop glances_historique"
    assert commande_interrupteur_collecteur(True) == "docker start glances_historique"


def test_build_historique_glances_cmd():
    cmd = build_historique_glances_cmd("glances; rm -rf /")
    assert "'glances; rm -rf /'" in cmd
    assert "61208/api/5/" in cmd and "/history" in cmd


def test_points_depuis_historique_glances_sur_la_fixture():
    points = points_depuis_historique_glances(_fixture("glances_historique_memoire.json"))
    # 20 relevés toutes les 2 s = 40 s → 4 ou 5 tranches de 10 s selon l'alignement.
    assert 4 <= len(points) <= 5
    for point in points:
        # Pas de `min5` dans l'historique de Glances 5 : charge estimée depuis
        # `min1` (0,4 constant) → 0,4 / 4 cœurs.
        assert point["charge_pct"] == 10.0
        assert point["reseau_rx_kbps"] == 40.0      # docker0 (doublon) ignoré
        assert point["disque_lecture_kbps"] == 20.0  # sda2 (partition) ignorée
        assert point["swap_pct"] == 0.0
        assert "temperature_max" not in point        # Glances ne la garde pas
    assert points[0]["horodatage"] < points[-1]["horodatage"]


def test_charge_estimee_depuis_min1_sur_5_minutes():
    """Glances 5 n'historise que min1/min15 : la charge 5 min d'une tranche
    est la moyenne de min1 sur les 5 minutes qui la précèdent."""
    instants = [1000 + 60 * i for i in range(10)]       # une valeur par minute
    min1 = [0.0] * 5 + [2.0] * 5
    texte = json.dumps({
        "load": {"cpucore": 2},
        "historique": {"load": {"timestamps": instants,
                                "series": {"min1": min1, "min15": [0.1] * 10}}},
    })
    points = points_depuis_historique_glances(texte, pas=60)
    assert len(points) == 10
    assert points[0]["charge_min5"] == 0.0
    # 5e minute de charge : fenêtre (t-300, t] = 5 valeurs à 2,0 → 2,0.
    assert points[-1]["charge_min5"] == 2.0
    # Première minute à 2,0 : 1 valeur à 2,0 sur 5 → 0,4 → 20 % de 2 cœurs.
    assert points[5]["charge_min5"] == 0.4
    assert points[5]["charge_pct"] == 20.0


def test_points_depuis_historique_glances_sans_swap_ni_donnees():
    texte = ('{"load": {"cpucore": 2}, "memswap": {"total": 0}, "historique": '
             '{"memswap": {"timestamps": [1000], "series": {"percent": [5]}}}}')
    assert points_depuis_historique_glances(texte) == []
    assert points_depuis_historique_glances("pas du json") == []
    assert points_depuis_historique_glances('{"historique": 3}') == []


def test_inserer_historique_glances_sans_doublon():
    existants = [_point("2026-12-08T09:00:00", a=1), _point("2026-12-08T10:00:10", a=2),
                 _point("2026-12-08T10:30:00", a=3)]
    importes = [_point("2026-12-08T10:00:00", b=1), _point("2026-12-08T10:20:00", b=2)]
    fusion = inserer_historique_glances(existants, importes)
    assert [p["horodatage"] for p in fusion] == [
        "2026-12-08T09:00:00", "2026-12-08T10:00:00", "2026-12-08T10:20:00", "2026-12-08T10:30:00"]


def test_enveloppe_glances_5_des_plugins_collection():
    """`/api/5/sensors` (et network, diskio) rend {"data": [...]}, pas une liste."""
    texte = ('{"sensors": {"_key": "label", "data": [{"label": "CPU", "value": 55, '
             '"unit": "C", "type": "temperature_core"}]}, '
             '"network": {"data": [{"interface_name": "eth0", "bytes_recv": 1024, "bytes_sent": 0}]}}')
    snap = parser_snapshot(texte)
    assert capteur_temperature_max(snap.capteurs).valeur == 55.0
    assert snap.reseau[0].rx_kbps == 1.0


# ------------------------- débit réseau du serveur, sans Glances (08/12/2026)
from core.glances import (  # noqa: E402
    CMD_RESEAU_HOTE,
    LectureReseau,
    debit_reseau_hote,
    libelle_capteur,
    parser_reseau_hote,
)


def test_parser_reseau_hote_sur_la_fixture():
    lecture = parser_reseau_hote(_fixture("proc_net_dev.txt"))
    assert lecture.instant == 86432.17
    assert lecture.compteurs["enp2s0"] == (9182736455, 2210554112)
    assert set(lecture.compteurs) == {"lo", "enp2s0", "docker0"}


def test_parser_reseau_hote_illisible():
    assert parser_reseau_hote("") is None
    assert parser_reseau_hote("pas un nombre\nlo: 1 2") is None


def test_debit_reseau_hote_moyenne_sur_l_intervalle_sans_docker():
    avant = LectureReseau(100.0, {"enp2s0": (0, 0), "docker0": (0, 0), "lo": (0, 0)})
    apres = LectureReseau(110.0, {"enp2s0": (102400, 10240), "docker0": (999999, 999999),
                                  "lo": (999999, 999999)})
    assert debit_reseau_hote(avant, apres) == (10.0, 1.0)


def test_debit_reseau_hote_cas_sans_calcul():
    lecture = LectureReseau(100.0, {"eth0": (5, 5)})
    assert debit_reseau_hote(None, lecture) is None
    # Serveur redémarré : l'horloge (uptime) recule.
    assert debit_reseau_hote(lecture, LectureReseau(3.0, {"eth0": (1, 1)})) is None
    # Compteur remis à zéro : interface ignorée pour cet intervalle.
    assert debit_reseau_hote(lecture, LectureReseau(110.0, {"eth0": (1, 1)})) == (0.0, 0.0)


def test_commande_reseau_hote_sans_sudo():
    assert CMD_RESEAU_HOTE == "cat /proc/uptime /proc/net/dev"


def test_libelle_capteur():
    assert libelle_capteur("Composite") == "SSD (NVMe)"
    assert libelle_capteur("Package id 0") == "Processeur"
    assert libelle_capteur("Core (mean)") == "Processeur (moyenne des cœurs)"
    assert libelle_capteur("  core   2 ") == "Cœur du processeur"
    assert libelle_capteur("Inconnu 7") == "Inconnu 7"


# ------------------------------------------ relecture de Glances après un trou
from core import glances  # noqa: E402


def _point_trou(heure: str, **mesures) -> dict:
    return {"horodatage": f"2026-12-18T{heure}", **mesures}


def test_releves_manques_selon_l_age_du_dernier_point():
    from datetime import datetime as dt
    historique = [_point_trou("13:03:49")]
    assert glances.releves_manques(historique, dt(2026, 12, 18, 13, 6, 28))
    assert not glances.releves_manques(historique, dt(2026, 12, 18, 13, 4, 20))
    assert not glances.releves_manques([], dt(2026, 12, 18, 13, 6, 28))
    assert not glances.releves_manques([{"horodatage": "illisible"}], dt(2026, 12, 18, 13, 6, 28))


def test_combler_trous_garde_le_direct_et_bouche_le_trou():
    """Cas du 18/12/2026 : rien entre 13:03:49 et 13:06:28. Les points de
    Glances tombant dans ce trou sont ajoutés ; ceux qui recouvrent des
    relevés en direct (porteurs de la température) sont écartés."""
    existants = [
        _point_trou("13:03:05", charge_pct=2.8, temperature_max=42.0),
        _point_trou("13:03:09", charge_pct=11.3, temperature_max=42.0),
        _point_trou("13:03:49", charge_pct=12.3, temperature_max=42.0),
        _point_trou("13:06:28", charge_pct=9.5, temperature_max=43.0),
    ]
    importes = [
        _point_trou("13:03:10", charge_pct=1.0),   # recouvre le direct → écarté
        _point_trou("13:04:30", charge_pct=10.0),  # dans le trou → ajouté
        _point_trou("13:05:20", charge_pct=11.0),  # dans le trou → ajouté
        _point_trou("13:06:20", charge_pct=1.0),   # trop près du point suivant → écarté
    ]
    resultat = glances.combler_trous(existants, importes)
    assert [p["horodatage"][-8:] for p in resultat] == [
        "13:03:05", "13:03:09", "13:03:49", "13:04:30", "13:05:20", "13:06:28",
    ]
    assert all("temperature_max" in p for p in resultat if p in existants)


def test_combler_trous_ajoute_avant_et_apres_les_points_connus():
    existants = [_point_trou("13:00:00", charge_pct=5.0)]
    importes = [_point_trou("12:59:00"), _point_trou("13:00:05"), _point_trou("13:01:00")]
    resultat = glances.combler_trous(existants, importes)
    assert [p["horodatage"][-8:] for p in resultat] == ["12:59:00", "13:00:00", "13:01:00"]


def test_combler_trous_sans_point_connu_reprend_tout():
    importes = [_point_trou("13:00:00"), _point_trou("13:00:10")]
    assert glances.combler_trous([], importes) == importes
