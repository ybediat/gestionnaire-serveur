"""tests/test_explorateur_disque.py — gestes d'écriture sur un disque de données (16/11/2026).

Choix de Yannis : depuis Stockage → Disques, l'explorateur d'un disque de DONNÉES
propose envoyer / renommer / supprimer un fichier partout à l'intérieur du point
de montage ; un conteneur en marche ne bloque pas (l'appli prévient avant).
Verrouillé ici : la règle des stacks ne change pas, la zone disque reste bornée
au point de montage, toujours monté, et aucun `rm -r` n'apparaît.
"""
from __future__ import annotations

import shlex
import shutil
import subprocess

import pytest

from modules.applications_v1 import (
    commande_envoi_dossier,
    commande_envoi_fichier,
    commande_renommage,
    commande_suppression_fichier,
    motif_zone_disque,
)

_TMP = "/tmp/gestionnaire-envoi.abcdef/fichier"
_DISQUE = "/mnt/donnees"


def _toutes(disque: str, base: str) -> list[str]:
    return [
        commande_envoi_fichier(_TMP, f"{base}/a.txt", disque=disque),
        commande_envoi_dossier(_TMP, f"{base}/dossier", 10, disque=disque),
        commande_renommage(f"{base}/a.txt", "b.txt", disque=disque),
        commande_suppression_fichier(f"{base}/a.txt", disque=disque),
    ]


def test_regle_des_stacks_inchangee():
    for cmd in _toutes("", "/opt/stacks/app"):
        assert '"$z"/*/*' in cmd
        assert "mountpoint" not in cmd
    # Les gardes « conteneur en marche » restent là où elles étaient.
    assert "exit 4" in commande_renommage("/opt/stacks/app/a", "b")
    assert "exit 4" in commande_suppression_fichier("/opt/stacks/app/a")
    assert "exit 4" in commande_envoi_fichier(_TMP, "/opt/stacks/app/a")
    with pytest.raises(ValueError):
        commande_renommage(f"{_DISQUE}/a", "b")       # hors stack, sans zone disque


def test_zone_disque_bornee_au_point_de_montage_toujours_monte():
    for cmd in _toutes(_DISQUE, _DISQUE + "/films"):
        assert f"z={_DISQUE}" in cmd
        assert 'mountpoint -q -- "$z"' in cmd
        assert '"$z"/?*' in cmd
        assert "exit 4" not in cmd          # l'appli prévient, le serveur ne bloque pas
        assert "rm -r" not in cmd and "rm -rf" not in cmd
        assert cmd.startswith("sudo sh -c ")
    assert "rm -f -- " in commande_suppression_fichier(f"{_DISQUE}/a", disque=_DISQUE)


@pytest.mark.parametrize("chemin, disque", [
    (_DISQUE, _DISQUE),                     # le point de montage lui-même
    ("/mnt/donneesX/a", _DISQUE),           # préfixe trompeur
    ("/mnt/donnees/../etc/passwd", _DISQUE),
    ("relatif/a", _DISQUE),
    ("/var/a", "/var"),                     # racine du système
    ("/a", "/"),
])
def test_motif_zone_disque_refuse(chemin, disque):
    assert motif_zone_disque(chemin, disque)
    with pytest.raises(ValueError):
        commande_suppression_fichier(chemin, disque=disque)


def test_motif_zone_disque_accepte_l_interieur():
    assert motif_zone_disque(f"{_DISQUE}/films/a.mkv", _DISQUE) == ""
    assert motif_zone_disque("/mnt/donnees/", _DISQUE + "/") != ""   # toujours le point


@pytest.mark.skipif(not shutil.which("sh") or not shutil.which("mountpoint"),
                    reason="sh + mountpoint requis")
def test_disque_demonte_refuse_sans_rien_toucher(tmp_path):
    """Un dossier qui n'est pas (ou plus) un point de montage : refus, code 3."""
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    cmd = commande_renommage(str(tmp_path / "a.txt"), "b.txt", disque=str(tmp_path))
    script = shlex.split(cmd)[3]            # sudo sh -c '<script>'
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
    assert r.returncode == 3
    assert "plus monté" in r.stderr
    assert (tmp_path / "a.txt").exists() and not (tmp_path / "b.txt").exists()
