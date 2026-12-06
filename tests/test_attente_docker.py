"""Docker attend les disques (26/11/2026) — logique pure, sans Qt.

Choix de Yannis : si un disque de données attendu manque au démarrage, Docker
ne démarre pas (plutôt que de laisser Jellyfin et les *arr écrire dans un
dossier vide du disque système).
"""
import os
import shlex
import shutil
import subprocess
from dataclasses import replace

import pytest

from core import montages
from core.ssh import FakeSshService
from modules.disque import parse_lsblk


def _devices():
    chemin = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures",
                          "lsblk_montages.txt")
    with open(chemin, encoding="utf-8") as f:
        return parse_lsblk(f.read())


FSTAB = montages.parse_fstab(
    "UUID=1 /mnt/films ext4 defaults,nofail 0 2\n"
    "# UUID=2 /mnt/ancien ext4 defaults,nofail 0 2\n"
    "/dev/sdc /mnt/donnees ext4 defaults 0 2\n"
)


def test_lecture_normalisee():
    texte = (
        "etat=Failed\r\n# commentaire RequiresMountsFor=/mnt/x\n[Unit]\n"
        "requiresmountsfor = /mnt/films /mnt/donnees/\n"
        "RequiresMountsFor=/mnt/films /srv/photos\n"
    )
    attente = montages.parse_attente_docker(texte)
    assert attente.etat == montages.DOCKER_ARRETE
    assert attente.points == ["/mnt/films", "/mnt/donnees", "/srv/photos"]
    assert montages.parse_attente_docker("etat=active\n").etat == montages.DOCKER_ACTIF
    assert montages.parse_attente_docker("etat=activating").etat == montages.DOCKER_DEMARRAGE
    assert montages.parse_attente_docker("etat=\n").etat == ""
    assert montages.parse_attente_docker("").points == []


def test_seuls_les_points_declares_comptent():
    attente = montages.AttenteDocker(montages.DOCKER_ARRETE,
                                     ["/mnt/films", "/mnt/ancien", "/mnt/donnees"])
    # /mnt/ancien est commenté dans fstab : systemd n'a rien à attendre.
    assert montages.points_attendus(attente, FSTAB) == ["/mnt/films", "/mnt/donnees"]
    assert montages.points_attendus(None, FSTAB) == []


def test_docker_bloque_seulement_si_un_disque_attendu_manque():
    devices = _devices()               # /mnt/donnees monté, /mnt/films absent
    attente = montages.AttenteDocker(montages.DOCKER_ARRETE, ["/mnt/donnees"])
    assert montages.points_attendus_absents(attente, devices, FSTAB) == []
    assert not montages.docker_bloque_par_disque(attente, devices, FSTAB)
    attente.points.append("/mnt/films")
    assert montages.points_attendus_absents(attente, devices, FSTAB) == ["/mnt/films"]
    assert montages.docker_bloque_par_disque(attente, devices, FSTAB)
    # Docker en marche : rien n'est bloqué, même s'il manque un disque.
    assert not montages.docker_bloque_par_disque(
        replace(attente, etat=montages.DOCKER_ACTIF), devices, FSTAB)


def test_basculer_un_point():
    assert montages.points_attente_modifies(["/mnt/a"], " /mnt/b/ ", True) == ["/mnt/a", "/mnt/b"]
    assert montages.points_attente_modifies(["/mnt/a", "/mnt/b"], "/mnt/a", False) == ["/mnt/b"]
    assert montages.points_attente_modifies(["/mnt/a"], "/mnt/a", True) == ["/mnt/a"]


def test_ecriture_valide_les_points_et_reste_du_shell_valide(tmp_path):
    cmd = montages.build_attente_docker_ecriture_cmd(["/mnt/films", "/mnt/films", "/srv/x"])
    assert cmd.startswith("sudo sh -c ")
    script = shlex.split(cmd)[3]
    assert "RequiresMountsFor=/mnt/films /srv/x" in script
    assert "rm " not in script and "systemctl restart" not in script
    assert script.index("mv -f") < script.index("systemctl daemon-reload")
    # Liste vide : un fichier sans directive (jamais de suppression).
    vide = shlex.split(montages.build_attente_docker_ecriture_cmd([]))[3]
    assert "RequiresMountsFor" not in vide and "[Unit]" in vide
    for mauvais in ("/etc", "/mnt/a b", "/mnt/$(id)", "/mnt/\"x"):
        with pytest.raises(montages.ErreurMontage):
            montages.build_attente_docker_ecriture_cmd([mauvais])
    # Exécuté pour de vrai, ailleurs que dans /etc : le fichier se relit.
    # En dernier, et sauté sans shell POSIX (Windows sans Git Bash).
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    dossier = tmp_path / "docker.service.d"
    # Chemin à barres obliques : sous Git Bash, « C:\\… » ne passe pas.
    local = (script.replace(montages.DOSSIER_COMPLEMENTS_DOCKER, dossier.as_posix())
             .replace("systemctl daemon-reload", "true"))
    assert subprocess.run([sh, "-c", local]).returncode == 0
    relu = montages.parse_attente_docker(
        (dossier / "gestionnaire-disques.conf").read_text(encoding="utf-8"))
    assert relu.points == ["/mnt/films", "/srv/x"]


def test_commandes_ont_une_reponse_factice():
    ssh = FakeSshService()
    lecture = ssh.run(montages.build_attente_docker_lecture_cmd())
    assert lecture.exit_code == 0
    attente = montages.parse_attente_docker(lecture.stdout)
    assert attente.etat == montages.DOCKER_ACTIF and attente.points == ["/mnt/donnees"]
    assert ssh.run(montages.build_attente_docker_ecriture_cmd(["/mnt/x"])).exit_code == 0
    assert ssh.run(montages.build_demarrer_docker_cmd()).exit_code == 0

