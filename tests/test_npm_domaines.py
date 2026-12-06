"""tests/test_npm_domaines.py — extraction des domaines NPM (core/npm_domaines).

Le parseur est calé sur un VRAI fichier `/data/nginx/proxy_host/1.conf` fourni
par l'utilisateur (map $scheme, set $server, server_name…), pour ne pas dériver
de la réalité. On consomme aussi la fixture --fake, pour qu'elle reste juste.
"""
from __future__ import annotations

import os

import core.npm_domaines as npm
from core.fake_fixtures import FIXTURES_DIR

# Extrait RÉEL d'un fichier de conf NPM (dockge.local), tel que collé par
# l'utilisateur : le map et le `set $server "dockge"` NE doivent PAS être pris
# pour des noms de domaine.
CONF_REEL = """\
# ------------------------------------------------------------
# dockge.local
# ------------------------------------------------------------

map $scheme $hsts_header {
    https   "max-age=63072000; preload";
}

server {
  set $forward_scheme http;
  set $server         "dockge";
  set $port           5001;

  listen 80;
listen [::]:80;

  server_name dockge.local;
http2 off;

  access_log /data/logs/proxy-host-1_access.log proxy;
}
"""


def test_extraire_un_seul_domaine_du_conf_reel():
    assert npm.extraire_domaines(CONF_REEL) == ["dockge.local"]


def test_map_et_set_server_ne_sont_pas_pris_pour_des_domaines():
    # Aucun faux positif : ni "$scheme", ni "dockge" (issu de set $server).
    domaines = npm.extraire_domaines(CONF_REEL)
    assert "dockge" not in domaines
    assert all("$" not in d for d in domaines)


def test_plusieurs_domaines_sur_une_ligne():
    sortie = "  server_name jellyfin.local media.local;\n"
    assert npm.extraire_domaines(sortie) == ["jellyfin.local", "media.local"]


def test_catch_all_et_joker_sont_ecartes():
    sortie = (
        "  server_name _;\n"
        "  server_name *.exemple.fr;\n"
        "  server_name vrai.exemple.fr;\n"
    )
    assert npm.extraire_domaines(sortie) == ["vrai.exemple.fr"]


def test_ligne_commentee_ignoree():
    sortie = "# server_name commentaire.fr;\n  server_name actif.fr;\n"
    assert npm.extraire_domaines(sortie) == ["actif.fr"]


def test_dedoublonne_et_trie():
    sortie = (
        "  server_name b.fr;\n"
        "  server_name a.fr;\n"
        "  server_name a.fr;\n"
    )
    assert npm.extraire_domaines(sortie) == ["a.fr", "b.fr"]


def test_sortie_vide():
    assert npm.extraire_domaines("") == []
    assert npm.extraire_domaines(None) == []


def test_commande_cible_le_bon_chemin():
    cmd = npm.commande_server_names("npm-app-1")
    assert "docker exec npm-app-1" in cmd
    assert "/data/nginx/proxy_host/" in cmd
    assert "|| true" in cmd  # aucun hôte = sortie vide, jamais un échec


def test_detecter_conteneur_npm():
    class Faux:
        def __init__(self, name, image):
            self.name = name
            self.image = image

    conteneurs = [
        Faux("dockge", "louislam/dockge:1"),
        Faux("npm-app-1", "jc21/nginx-proxy-manager:latest"),
    ]
    assert npm.detecter_conteneur_npm(conteneurs) == "npm-app-1"
    assert npm.detecter_conteneur_npm([Faux("x", "nginx:latest")]) is None
    assert npm.detecter_conteneur_npm([]) is None


def test_fixture_fake_est_coherente():
    # La fixture servie en --fake doit produire exactement les domaines attendus
    # (et écarter le catch-all `_`) : elle ne dérive pas de ce que parse le code.
    chemin = os.path.join(FIXTURES_DIR, "npm_server_names.txt")
    with open(chemin, encoding="utf-8") as fichier:
        sortie = fichier.read()
    assert npm.extraire_domaines(sortie) == [
        "dockge.local",
        "jellyfin.local",
        "media.local",
        "nextcloud.local",
        "npm.local",
    ]
