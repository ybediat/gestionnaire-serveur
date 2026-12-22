"""tests/test_traefik_domaines.py — domaines lus sur l'API de Traefik (voie Pangolin)."""
from __future__ import annotations

import os

import core.traefik_domaines as traefik
from core.fake_fixtures import FIXTURES_DIR


class _Faux:
    def __init__(self, name, image):
        self.name = name
        self.image = image


def test_regle_simple():
    sortie = '[{"rule":"Host(`dockge.exemple.fr`)"}]'
    assert traefik.extraire_domaines(sortie) == ["dockge.exemple.fr"]


def test_regle_composee_garde_le_nom():
    # Go échappe `&&` en & dans le JSON : sans effet sur l'extraction.
    sortie = r'{"rule":"Host(`pangolin.exemple.fr`) && PathPrefix(`/api/v1`)"}'
    assert traefik.extraire_domaines(sortie) == ["pangolin.exemple.fr"]


def test_hostregexp_hostsni_et_pathprefix_ecartes():
    sortie = (
        '{"rule":"HostRegexp(`^.+\\\\.exemple\\\\.fr$`)"}'
        '{"rule":"HostSNI(`*`)"}'
        '{"rule":"PathPrefix(`/api`)"}'
    )
    assert traefik.extraire_domaines(sortie) == []


def test_dedoublonne_trie_et_minuscule():
    sortie = (
        '{"rule":"Host(`B.exemple.fr`)"}'
        '{"rule":"Host(`a.exemple.fr`)"}'
        '{"rule":"Host(`b.exemple.fr`)"}'
    )
    assert traefik.extraire_domaines(sortie) == ["a.exemple.fr", "b.exemple.fr"]


def test_sortie_vide():
    assert traefik.extraire_domaines("") == []
    assert traefik.extraire_domaines(None) == []


def test_commande_interroge_l_api_locale():
    cmd = traefik.commande_routeurs("traefik")
    assert cmd.startswith("docker exec traefik ")
    assert "http://127.0.0.1:8080/api/http/routers" in cmd
    assert "|| true" not in cmd  # un échec doit remonter, pas passer pour « aucun domaine »


def test_detecter_conteneur_traefik():
    conteneurs = [
        _Faux("pangolin", "docker.io/fosrl/pangolin:1.22.2"),
        _Faux("traefik", "docker.io/traefik:v3.7"),
    ]
    assert traefik.detecter_conteneur_traefik(conteneurs) == "traefik"
    assert traefik.detecter_conteneur_traefik([_Faux("x", "nginx:latest")]) is None
    assert traefik.detecter_conteneur_traefik([]) is None


def test_est_conteneur_traefik():
    conteneurs = [_Faux("traefik", "traefik:v3.7"), _Faux("npm", "jc21/nginx-proxy-manager:2")]
    assert traefik.est_conteneur_traefik(conteneurs, "traefik")
    assert not traefik.est_conteneur_traefik(conteneurs, "npm")
    assert not traefik.est_conteneur_traefik(conteneurs, "absent")


def test_fixture_fake_est_coherente():
    chemin = os.path.join(FIXTURES_DIR, "traefik_routers.json")
    with open(chemin, encoding="utf-8") as fichier:
        sortie = fichier.read()
    assert traefik.extraire_domaines(sortie) == [
        "dockge.exemple.fr",
        "pangolin.exemple.fr",
    ]
