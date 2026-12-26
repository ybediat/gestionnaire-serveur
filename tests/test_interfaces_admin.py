"""tests/test_interfaces_admin.py — Interfaces d'administration limitées au serveur.

Règle posée le 12/10/2026 : une interface d'administration ne s'expose pas, on va
jusqu'à elle. Dans tous les parcours, son port est publié sur `127.0.0.1` seulement
et l'application l'ouvre par son tunnel SSH. Docker publiant ses ports au-dessus
d'ufw, c'est l'adresse d'écoute du compose — et non une règle ufw — qui protège :
aucune de ces interfaces n'a donc de `ufw allow`, et aucun texte ne propose une
adresse `http://__HOST_LAN__:<port>` qui ne répondrait pas.

Les services destinés au réseau (DNS d'AdGuard, SFTP, port d'échange BitTorrent,
web public de NPM, Mumble, Minecraft, Tor) ne sont pas concernés.
"""
from __future__ import annotations

import re

import pytest

from core.parcours import charger_parcours

# (parcours, port HÔTE de l'interface d'administration)
_INTERFACES = [
    ("docker_apps", 5001),    # Dockge
    ("docker_apps", 3001),    # Uptime Kuma
    ("acces_services", 81),   # administration de NPM (voie modulaire)
    ("docker_apps", 8082),    # SFTPGo (interface web = administration)
    ("docker_apps", 61208),   # Glances
    ("acces_services", 51821),  # wg-easy
    ("catalogue", 5050),      # pgAdmin
    ("catalogue", 8081),      # Adminer
    ("catalogue", 3000),      # console d'AdGuard Home
    ("catalogue", 8025),      # Mailpit
    ("arr_stack", 9696),      # Prowlarr
    ("arr_stack", 8080),      # interface web de qBittorrent
    ("arr_stack", 8989),      # Sonarr
    ("arr_stack", 7878),      # Radarr
    ("arr_stack", 6767),      # Bazarr
    ("arr_stack", 5055),      # Seerr (assistant de premier lancement ; les proches passent par le proxy)
]

_CHAMPS_TEXTE = ("essentiel", "explication", "aller_plus_loin", "aide_echec", "bilan")


def _parcours(pid):
    charge = charger_parcours(pid)
    assert charge is not None, pid
    return charge[0]


def _commandes(parcours) -> str:
    return "\n".join(c.shell for e in parcours.etapes for c in e.commandes)


def _textes(parcours) -> str:
    return "\n".join(
        str(getattr(e, champ) or "") for e in parcours.etapes for champ in _CHAMPS_TEXTE
    ) + "\n" + (parcours.description or "")


@pytest.mark.parametrize("pid,port", _INTERFACES)
def test_interface_publiee_sur_le_serveur_seul(pid, port):
    """Le compose écrit (dans les commandes) lie le port à 127.0.0.1, jamais à
    toutes les adresses."""
    commandes = _commandes(_parcours(pid))
    assert re.search(rf"127\.0\.0\.1:{port}:\d+", commandes), f"{pid} : {port} non confiné"
    assert not re.search(rf"(?m)^\s+- \"?{port}:\d+", commandes), f"{pid} : {port} publié partout"


@pytest.mark.parametrize("pid,port", _INTERFACES)
def test_aucune_regle_ufw_pour_une_interface_confinee(pid, port):
    assert not re.search(rf"ufw allow {port}/", _commandes(_parcours(pid))), (pid, port)


@pytest.mark.parametrize("pid,port", _INTERFACES)
def test_aucune_adresse_lan_proposee_pour_une_interface_confinee(pid, port):
    assert f"__HOST_LAN__:{port}" not in _textes(_parcours(pid)), (pid, port)
