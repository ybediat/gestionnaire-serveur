"""Garde de version de l'étape « Déployer AutoKuma » (relecture du 31/12/2026).

Les compose ne sont jamais réécrits : un serveur installé avant le passage en
Kuma 2 garde Kuma 1. L'étape doit le reconnaître et le dire, sans jamais
convertir Kuma elle-même (conversion irréversible). Le script est joué ici par
`sh` quand il existe, avec un faux `docker` qui répond l'image de Kuma.
"""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from core.parcours import reecrire_sudo
from core.ssh import FakeSshService
from parcours import docker_apps as da
from parcours.docker_apps import get_parcours


def _etape(etape_id):
    return next(e for e in get_parcours().etapes if e.etape_id == etape_id)


def test_premiere_commande_et_check_portent_la_garde():
    etape = _etape("autokuma")
    assert etape.commandes[0].shell == da._GARDE_AUTOKUMA_VERSION_KUMA
    assert etape.check == da._CHECK_AUTOKUMA
    assert da._SCRIPT_GARDE_AUTOKUMA in da._SCRIPT_CHECK_AUTOKUMA


def test_la_garde_ne_modifie_rien():
    """Lecture seule : ni écriture, ni `docker compose`, ni changement d'image."""
    script = da._SCRIPT_GARDE_AUTOKUMA
    for interdit in ("compose up", "compose pull", "sed -i", "tee ", "rm ", "> \"$f\"", "docker pull"):
        assert interdit not in script, interdit
    # Un seul `sudo` par commande (jamais deux dans une lecture).
    assert da._CHECK_AUTOKUMA.count("sudo ") == 1
    assert da._GARDE_AUTOKUMA_VERSION_KUMA.count("sudo ") == 1


@pytest.mark.parametrize("commande", ["_GARDE_AUTOKUMA_VERSION_KUMA", "_CHECK_AUTOKUMA"])
def test_reponse_factice(commande):
    cmd = getattr(da, commande).replace("__STACKS_DIR__", "/opt/stacks")
    for variante in (cmd, reecrire_sudo(cmd)):
        trouve, _corps, code = FakeSshService._match(variante)
        assert trouve and code == 0


_SH = shutil.which("sh")


@pytest.mark.skipif(_SH is None or os.name == "nt",
                    reason="sh absent (ou Git Bash : chemins Windows, voir la mémoire des tests)")
@pytest.mark.parametrize("image,compose,attendu", [
    ("louislam/uptime-kuma:1", None, 1),
    ("louislam/uptime-kuma:1.23.16", None, 1),
    ("louislam/uptime-kuma:1", "ghcr.io/bigboot/autokuma:uptime-kuma-v1-master", 0),
    ("louislam/uptime-kuma:1", "ghcr.io/bigboot/autokuma:2", 1),
    ("louislam/uptime-kuma:2", None, 0),
    ("louislam/uptime-kuma:2", "ghcr.io/bigboot/autokuma:2", 0),
    ("louislam/uptime-kuma:2", "ghcr.io/bigboot/autokuma:uptime-kuma-v1-master", 1),
    ("", None, 0),      # Kuma absent : l'étape suit son cours (requiert le dit déjà)
])
def test_garde_jouee(tmp_path, image, compose, attendu):
    stacks = tmp_path / "stacks"
    (stacks / "autokuma").mkdir(parents=True)
    if compose:
        (stacks / "autokuma" / "compose.yaml").write_text(f"image: {compose}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    faux = bin_dir / "docker"
    faux.write_text(f'#!/bin/sh\n[ -n "{image}" ] && echo "{image}" || exit 1\n')
    faux.chmod(0o755)
    script = da._SCRIPT_GARDE_AUTOKUMA.replace("__STACKS_DIR__", str(stacks))
    res = subprocess.run([_SH, "-c", script], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
    assert res.returncode == attendu, res.stderr
    if attendu:
        assert "relancez cette étape" in res.stderr
