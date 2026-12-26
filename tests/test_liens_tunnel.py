"""tests/test_liens_tunnel.py — liens `tunnel:<conteneur>/<port>` (06/09/2026).

Un parcours qui dit « ouvrez http://__HOST_LAN__:5001 » parle d'une adresse qui
n'existe que sur le réseau local du serveur. Le lien `[texte](tunnel:dockge/5001)`
ouvre la même interface par une redirection SSH, sans quitter le parcours.

Trois garanties, testées comme des DONNÉES (sans Qt) :

1. l'analyse d'un lien (`analyser_lien_tunnel`) accepte le format et rien d'autre ;
2. le choix de la connexion (`choisir_service_tunnel`) préfère celle de
   l'application, sauf serveur visiblement différent ;
3. aucun lien `tunnel:` livré n'est mal formé, et sa clé correspond à un
   `container_name:` réellement déclaré par un parcours (jumeau des tests
   anti-lien-mort du lexique et des fiches).
"""
from __future__ import annotations

import re
from pathlib import Path

from core.parcours import (
    analyser_lien_tunnel,
    bloc_ouvrir_a_distance,
    charger_tous_les_parcours,
    choisir_service_tunnel,
    lien_tunnel,
)

RACINE_PARCOURS = Path(__file__).resolve().parent.parent / "parcours"


# ── Analyse d'un lien ───────────────────────────────────────────────────────
def test_analyse_un_lien_bien_forme():
    assert analyser_lien_tunnel("dockge/5001") == ("dockge", 5001)
    assert analyser_lien_tunnel("uptime-kuma/3001") == ("uptime-kuma", 3001)
    assert analyser_lien_tunnel("nginx-proxy-manager/81") == ("nginx-proxy-manager", 81)


def test_analyse_tolere_les_bords():
    """QUrl peut rendre un chemin avec une barre de tête : ça reste valide."""
    assert analyser_lien_tunnel("/dockge/5001/") == ("dockge", 5001)
    assert analyser_lien_tunnel("  dockge/5001  ") == ("dockge", 5001)


def test_analyse_refuse_ce_qui_n_est_pas_un_lien():
    """Rien d'ambigu : un lien douteux rend None, la page ne fait rien."""
    for mauvais in (
        "",
        "dockge",                 # pas de port
        "dockge/",                # port vide
        "dockge/abc",             # port non numérique
        "dockge/0",               # port hors bornes
        "dockge/70000",           # port hors bornes
        "dockge/5001/extra",      # segment de trop
        "../etc/5001",            # traversée de chemin
        "/5001",                  # pas de conteneur
    ):
        assert analyser_lien_tunnel(mauvais) is None, mauvais


def test_lien_tunnel_rend_le_markdown_attendu():
    assert lien_tunnel("dockge", 5001, "ouvrir") == "[ouvrir](tunnel:dockge/5001)"


def test_bloc_est_relisible_par_l_analyse():
    """Le bloc rédigé et l'analyseur parlent bien le même format."""
    bloc = bloc_ouvrir_a_distance("uptime-kuma", 3001, "Uptime Kuma")
    liens = re.findall(r"\]\(tunnel:([^\)]+)\)", bloc)
    assert liens == ["uptime-kuma/3001"]
    assert analyser_lien_tunnel(liens[0]) == ("uptime-kuma", 3001)
    # Il dit les deux chemins : le lien, ET le geste du Tableau de bord.
    assert "Tableau de bord" in bloc


# ── Choix de la connexion SSH ───────────────────────────────────────────────
def test_choix_prefere_la_connexion_de_l_application():
    """Elle survit au parcours et se referme depuis le Tableau de bord."""
    assert choisir_service_tunnel(True, "192.168.1.50", True, "192.168.1.50") == "app"
    assert choisir_service_tunnel(True, "", True, "") == "app"
    assert choisir_service_tunnel(True, "192.168.1.50", True, "") == "app"


def test_choix_bascule_sur_le_parcours_si_autre_serveur():
    """Installer un serveur neuf pendant que l'appli est branchée sur l'ancien :
    « ouvrir Dockge » doit joindre CELUI QU'ON INSTALLE."""
    assert choisir_service_tunnel(True, "192.168.1.50", True, "192.168.1.77") == "parcours"


def test_choix_se_rabat_sur_ce_qui_est_connecte():
    assert choisir_service_tunnel(False, "", True, "192.168.1.77") == "parcours"
    assert choisir_service_tunnel(True, "192.168.1.50", False, "") == "app"
    assert choisir_service_tunnel(False, "", False, "") is None


# ── Anti-lien-mort ──────────────────────────────────────────────────────────
def _liens_livres() -> list[tuple[str, str]]:
    """(parcours_id, cible) de tous les liens `tunnel:` des parcours chargés."""
    liens: list[tuple[str, str]] = []
    for parcours, _, _ in charger_tous_les_parcours():
        textes = [parcours.description]
        for etape in parcours.etapes:
            textes += [
                etape.explication,
                etape.essentiel,
                etape.aller_plus_loin,
                etape.aide_echec,
                etape.bilan,
            ]
            textes += [c.legende for c in etape.commandes]
        for texte in textes:
            if texte:
                liens += [
                    (parcours.parcours_id, cible)
                    for cible in re.findall(r"\]\(tunnel:([^\)]+)\)", texte)
                ]
    return liens


def _conteneurs_declares() -> set[str]:
    """Tous les `container_name:` écrits dans les composes des parcours."""
    noms: set[str] = set()
    for fichier in RACINE_PARCOURS.glob("*.py"):
        source = fichier.read_text(encoding="utf-8")
        noms |= set(re.findall(r"container_name:\s*([A-Za-z0-9._-]+)", source))
    return noms


def test_des_liens_tunnel_sont_livres():
    """Garde-fou : si le câblage disparaît, ce test le dit."""
    assert _liens_livres(), "Aucun lien tunnel: trouvé — le câblage a disparu ?"


def test_aucun_lien_tunnel_mal_forme():
    for parcours_id, cible in _liens_livres():
        assert analyser_lien_tunnel(cible) is not None, f"{parcours_id} : « {cible} »"


def test_chaque_lien_tunnel_vise_un_conteneur_declare():
    """La clé du lien est le nom du conteneur : une faute de frappe s'y verrait
    seulement à l'usage (redirection nommée n'importe comment dans le Tableau de
    bord). On la rattrape ici, contre les composes réellement livrés."""
    declares = _conteneurs_declares()
    assert declares, "Aucun container_name trouvé dans parcours/ — test à revoir"
    for parcours_id, cible in _liens_livres():
        nom, _port = analyser_lien_tunnel(cible)
        assert nom in declares, f"{parcours_id} : conteneur inconnu « {nom} »"
