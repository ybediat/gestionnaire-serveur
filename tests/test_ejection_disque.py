"""Éjecter un disque externe depuis l'onglet Disques (26/11/2026) — logique
pure, sans Qt : démonter, refermer, puis mettre hors tension, avec la garde
d'identité rejouée sur le serveur."""
import os
import shlex
import shutil
import subprocess

import pytest

from core import montages
from core.ssh import FakeSshService
from modules.disque import parse_lsblk


def _devices():
    chemin = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures",
                          "lsblk_montages.txt")
    with open(chemin, encoding="utf-8") as f:
        return parse_lsblk(f.read())

def test_ejection_demonte_referme_puis_coupe():
    devices = _devices()
    etapes = montages.etapes_ejection(devices, "sdb")
    assert [l for l, _c in etapes] == [
        "démontage de /mnt/sauvegardes", "verrouillage de /dev/mapper/sauvegardes",
        "mise hors tension"]
    assert all(c.startswith("sudo ") for _l, c in etapes)
    assert [l for l, _c in montages.etapes_ejection(devices, "sdd")] == ["mise hors tension"]
    assert montages.points_du_disque(devices, "sdb") == ["/mnt/sauvegardes"]
    with pytest.raises(montages.ErreurMontage):
        montages.etapes_ejection(devices, "sdb1")


def test_ejection_rejoue_la_garde_sur_le_serveur():
    script = shlex.split(montages.build_ejecter_cmd("/dev/sdd", 53687091200, "SN 42"))[3]
    assert script.index("lsblk -dnbo SIZE") < script.index("power-off")
    assert "53687091200" in script and "SN42" in script
    assert "MOUNTPOINT" in script and "grep -qx crypt" in script
    assert "/sys/block/sdd/device/delete" in script
    # Relecture du 26/11/2026 : les montages des conteneurs aussi (lsblk ne
    # voit que ceux de l'hôte), avant la mise hors tension.
    assert script.index("/proc/[0-9]*/mountinfo") < script.index("power-off")
    assert "MAJ:MIN" in script
    assert "wipefs" not in script and "mkfs" not in script and " dd " not in script
    for mauvais in ("/dev/sda1", "/dev/nvme0n1", "/dev/sdd;x", "sdd", "/dev/mapper/x"):
        with pytest.raises(montages.ErreurMontage):
            montages.build_ejecter_cmd(mauvais, 1, "")
    assert FakeSshService().run(montages.build_ejecter_cmd("/dev/sdd", 1, "")).exit_code == 0


def test_script_d_ejection_est_du_shell_valide(tmp_path):
    fichier = tmp_path / "s.sh"
    fichier.write_text(shlex.split(montages.build_ejecter_cmd("/dev/sdd", 1, ""))[3],
                       encoding="utf-8")
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    assert subprocess.run([sh, "-n", str(fichier)]).returncode == 0
