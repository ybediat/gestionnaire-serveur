"""Tests de `core/glances.py` — supervision avancée (marge dashboard).

Logique pure, sans Qt : détection, construction de commande, parseurs de
`/api/4/all`, agrégats et historique borné.
"""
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
    assert "api/4/all" in cmd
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
