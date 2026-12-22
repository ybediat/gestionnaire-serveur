"""Relecture avant la bêta (21/12/2026), partie disques — logique pure, sans Qt.

Ce qui ne doit jamais effacer ou abîmer des données sans le vouloir :
- « Préparer » (Sauvegardes → Destination) a les mêmes refus que l'onglet Disques ;
- /etc/crypttab illisible n'est jamais lu comme « vide » ;
- la garde d'identité compare aussi les UUID vus au scan (disques sans série) ;
- un démontage refuse (et remonte) si un conteneur garde le disque ;
- la médiathèque ne se copie ni ne se vérifie depuis un disque absent.
"""
import os
import shlex
import shutil
import subprocess
from dataclasses import replace

import pytest

from core import mediatheque, montages
from modules.disque import build_safe_umount_cmd, parse_lsblk, prepare_guard

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")


def _load(nom: str) -> str:
    with open(os.path.join(FIXTURES, nom), encoding="utf-8") as f:
        return f.read()


def _config(**valeurs):
    class Config:
        def get(self, cle):
            if cle not in valeurs:
                raise KeyError(cle)
            return valeurs[cle]
    return Config()


def _sh(script: str, tmp_path, nom="s.sh"):
    """Exécute `script` avec sh ; sauté sans shell POSIX (Windows)."""
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    fichier = tmp_path / nom
    fichier.write_text(script, encoding="utf-8", newline="\n")
    return subprocess.run([sh, fichier.as_posix()], capture_output=True, text=True)


@pytest.fixture
def devices():
    # sdb (chiffré) démonté et verrouillé, sdc (données) démonté.
    devs = parse_lsblk(_load("lsblk_montages.txt"))
    devs = [d for d in devs if d.name != "sauvegardes"]
    return [replace(d, mountpoint="") if d.name == "sdc" else d for d in devs]


# ------------------------------------------------------------------ G1
def test_preparer_refuse_un_disque_declare_au_demarrage(devices):
    fstab = montages.parse_fstab("UUID=3f2a6b9e-1c4d-4e7f-a8b2-5d6e7f8a9b0c /mnt/donnees ext4 defaults 0 2\n")
    # Sans les gardes du démarrage (ancien comportement) : accepté.
    assert prepare_guard(devices, "sdc", "sda") is None
    motif = prepare_guard(devices, "sdc", "sda", fstab=fstab, crypttab=[],
                          avec_demarrage=True)
    assert motif and "déclaré au démarrage" in motif


def test_preparer_refuse_un_disque_de_donnees_chiffre(devices):
    config = _config(disques_donnees_chiffres=["99999999-8888-7777-6666-555555555555"])
    motif = prepare_guard(devices, "sdb", "sda", fstab=[], crypttab=[], config=config,
                          avec_demarrage=True)
    assert motif and "DONNÉES" in motif
    # Un disque chiffré qui n'est pas retenu comme disque de données : permis.
    assert prepare_guard(devices, "sdb", "sda", fstab=[], crypttab=[],
                         config=_config(disques_donnees_chiffres=[]),
                         avec_demarrage=True) is None


# ------------------------------------------------------------------ M2
def test_crypttab_illisible_refuse_un_disque_chiffre(devices):
    motif = montages.garde_formatage(devices, {}, "sdb", "sda", [], None)
    assert motif and "crypttab" in motif
    # Lu et vide : permis. Disque en clair : crypttab sans objet.
    assert montages.garde_formatage(devices, {}, "sdb", "sda", [], []) is None
    assert montages.garde_formatage(devices, {}, "sdc", "sda", [], None) is None


# ------------------------------------------------------------------ M3
def test_uuids_du_disque(devices):
    assert montages.uuids_du_disque(devices, "sdc") == ["3f2a6b9e-1c4d-4e7f-a8b2-5d6e7f8a9b0c"]
    assert montages.uuids_du_disque(devices, "sdd") == []


def test_garde_uuid_refuse_un_autre_disque_de_meme_taille(tmp_path):
    garde = montages._script_garde_identite(10, "", 22, ["AB-1", "cd-2"])
    ligne = next(l for l in garde.splitlines() if l.startswith("U="))
    for sortie, attendu in (("cd-2\\nab-1\\n\\n", 0), ("ef-3\\n", 22), ("", 22)):
        r = _sh(f"lsblk() {{ printf '{sortie}'; }}\nD=x\n{ligne}\n", tmp_path)
        assert r.returncode == attendu, (sortie, r.stderr)


def test_garde_uuid_refuse_un_identifiant_bizarre():
    with pytest.raises(montages.ErreurMontage):
        montages.build_formater_cmd("/dev/sdd", 1, "", "films", False, "", ["a'b"])


def test_formater_porte_la_garde_uuid():
    cmd = montages.build_formater_cmd("/dev/sdd", 1, "", "films", False, "", ["x-1"])
    script = shlex.split(cmd)[3]
    assert "lsblk -nro UUID" in script
    assert script.index("lsblk -nro UUID") < script.index("wipefs")


# ------------------------------------------------------------------ M1
def test_demontage_cherche_les_conteneurs_apres_umount():
    script = shlex.split(build_safe_umount_cmd("/dev/sdb1", "/mnt/donnees"))[3]
    assert script.index("umount") < script.index("mountinfo") < script.index("mount -o")
    assert "conteneur" in script


def test_demontage_syntaxe_sh(tmp_path):
    script = shlex.split(build_safe_umount_cmd("/dev/sdb1", "/mnt/donnees"))[3]
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    fichier = tmp_path / "u.sh"
    fichier.write_text(script, encoding="utf-8", newline="\n")
    assert subprocess.run([sh, "-n", fichier.as_posix()]).returncode == 0


# ------------------------------------------------------------------ M6
def test_point_declare_de_la_mediatheque():
    points = ["/", "/boot/efi", "/mnt", "/mnt/donnees"]
    assert mediatheque.point_declare_de("/mnt/donnees/mediatheque", points) == "/mnt/donnees"
    assert mediatheque.point_declare_de("/opt/stacks/mediatheque", points) == ""
    assert mediatheque.point_declare_de("/mnt/donnees2/m", points) == "/mnt"


def test_copie_et_verification_exigent_le_disque_de_depart():
    copie = shlex.split(mediatheque.build_copie_cmd(
        "/mnt/donnees/mediatheque", "/mnt/films", point_source="/mnt/donnees"))[3]
    verif = shlex.split(mediatheque.build_verification_cmd(
        "/mnt/donnees/mediatheque", "/mnt/films", "/mnt/donnees"))[3]
    for script in (copie, verif):
        assert 'mountpoint -q "/mnt/donnees"' in script
    assert copie.index('mountpoint -q "/mnt/donnees"') < copie.index("systemd-run")
    # La vérification refuse avant de conclure que « rien ne manque ».
    assert verif.startswith("ecarts=$(rsync -aHAXn ")
    assert verif.index("mountpoint -q") < verif.index('if [ -n "$ecarts" ]')
    # Sans point de départ (disque système, ancien état) : inchangé.
    assert "mountpoint -q \"/mnt/donnees\"" not in shlex.split(
        mediatheque.build_verification_cmd("/opt/stacks/mediatheque", "/mnt/films"))[3]


# ------------------------------------------------------------------ F8
def test_source_stable_remplace_un_nom_noyau_par_l_uuid(devices):
    monte = [replace(d, mountpoint="/mnt/sauvegardes") if d.name == "sdc" else d
             for d in devices]
    uuid = "3f2a6b9e-1c4d-4e7f-a8b2-5d6e7f8a9b0c"
    assert montages.source_stable("/dev/sdc", monte, "/mnt/sauvegardes") == \
        f"/dev/disk/by-uuid/{uuid}"
    # Pas monté au point de la destination : on ne sait pas qui porte ce nom.
    assert montages.source_stable("/dev/sdc", devices, "/mnt/sauvegardes") == "/dev/sdc"
    # Déjà stable : inchangé.
    stable = f"/dev/disk/by-uuid/{uuid}"
    assert montages.source_stable(stable, monte, "/mnt/sauvegardes") == stable
    assert montages.source_stable("/dev/mapper/sauvegardes", monte,
                                  "/mnt/sauvegardes") == "/dev/mapper/sauvegardes"
