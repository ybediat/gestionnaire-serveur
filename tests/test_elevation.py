"""tests/test_elevation.py — écriture élevée sous Linux (pkexec), sans vrai pkexec.

Un faux `pkexec` (script qui exécute simplement la commande reçue, ou qui
répond « refusé ») est placé en tête du PATH : on vérifie ainsi la vraie ligne
de commande et le vrai script shell, sur un fichier TEMPORAIRE — jamais le vrai
/etc/hosts. L'invite UAC de Windows, elle, ne s'automatise pas.
"""
from __future__ import annotations

import os
import shutil
import stat

import pytest

from core import elevation

# Shell POSIX requis (absent du PATH de PowerShell sous Windows).
pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("sh") is None, reason="shell POSIX requis (Linux)"
)


def _faux_pkexec(dossier, code_sortie=None):
    """Crée un faux pkexec : exécute la commande, ou sort avec `code_sortie`."""
    chemin = dossier / "pkexec"
    corps = f"exit {code_sortie}" if code_sortie is not None else 'exec "$@"'
    chemin.write_text(f"#!/bin/sh\n{corps}\n", encoding="utf-8")
    chemin.chmod(0o755)
    return chemin


@pytest.fixture
def hosts(tmp_path):
    fichier = tmp_path / "hosts"
    fichier.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    fichier.chmod(0o644)
    return fichier


def test_commande_passe_les_chemins_en_arguments():
    argv = elevation.commande_pkexec("/etc/hosts", "/tmp/x y", "/usr/bin/pkexec")
    assert argv[:3] == ["/usr/bin/pkexec", "/bin/sh", "-c"]
    # Les chemins ne sont jamais collés dans le script : arguments à part.
    assert "/etc/hosts" not in argv[3] and argv[-2:] == ["/etc/hosts", "/tmp/x y"]


def test_ecriture_avec_sauvegarde_et_droits_conserves(tmp_path, hosts, monkeypatch):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    _faux_pkexec(bin_)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(elevation, "_est_windows", lambda: False)

    texte = "127.0.0.1 localhost\n192.168.1.10 cloud.maison.lan\n"
    assert elevation.ecrire_avec_elevation(str(hosts), texte) is None
    assert hosts.read_text(encoding="utf-8") == texte
    assert (tmp_path / "hosts.bak").read_text(encoding="utf-8") == "127.0.0.1 localhost\n"
    assert stat.S_IMODE(hosts.stat().st_mode) == 0o644      # `cat >` garde les droits


def test_refus_de_l_autorisation(tmp_path, hosts, monkeypatch):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    _faux_pkexec(bin_, code_sortie=126)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(elevation, "_est_windows", lambda: False)

    resultat = elevation.ecrire_avec_elevation(str(hosts), "autre\n")
    assert resultat == elevation.ERREUR_ANNULE
    assert hosts.read_text(encoding="utf-8") == "127.0.0.1 localhost\n"   # intact


def test_sans_pkexec(hosts, monkeypatch):
    monkeypatch.setattr(elevation, "_est_windows", lambda: False)
    monkeypatch.setattr(elevation.shutil, "which", lambda _n: None)
    assert elevation.elevation_disponible() is False
    assert elevation.ecrire_avec_elevation(str(hosts), "x\n") == elevation.ERREUR_ECHEC
