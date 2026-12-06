"""Formater un disque depuis la page Stockage (26/11/2026) — logique pure, sans Qt.

Décision de Yannis : un disque vierge ou de données se formate avec un simple
avertissement, le disque attendu comme disque de sauvegarde avec la saisie de
son nom en plus ; chiffrement au choix. Restent refusés : le disque système, un
disque monté ou ouvert, un disque encore déclaré au démarrage.
"""
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core import montages
from modules.disque import parse_findmnt_source, parse_lsblk, system_disk_name

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")


def _verifier_syntaxe_sh(fichier) -> None:
    """`sh -n` sur le script ; sauté là où il n'y a pas de shell POSIX (Windows
    sans Git Bash dans le PATH), après les vérifications qui précèdent."""
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    assert subprocess.run([sh, "-n", str(fichier)]).returncode == 0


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


@pytest.fixture
def etat():
    sortie = _load("lsblk_montages.txt")
    devices = parse_lsblk(sortie)
    return SimpleNamespace(
        devices=devices,
        extras=montages.parse_lsblk_extras(sortie),
        systeme=system_disk_name(devices, parse_findmnt_source(_load("findmnt_root.txt"))),
        fstab=montages.parse_fstab(_load("fstab_donnees.txt")),
    )


# --------------------------------------------------------------------- garde
def test_garde_formatage(etat):
    g = lambda nom, fstab=etat.fstab, crypttab=None: montages.garde_formatage(
        etat.devices, etat.extras, nom, etat.systeme, fstab, crypttab)
    assert g("sdd") is None                       # vierge
    assert "système" in g("sda")
    assert "monté" in g("sdc")                    # données monté
    assert "monté" in g("sdb")                    # sauvegarde : mapper monté
    assert "invalide" in g("sda1")


def test_garde_formatage_refuse_un_volume_chiffre_ouvert(etat):
    # Mapper ouvert mais démonté : `wipefs` échouerait (« device busy »).
    devices = [replace(d, mountpoint="") if d.name == "sauvegardes" else d
               for d in etat.devices]
    motif = montages.garde_formatage(devices, etat.extras, "sdb", etat.systeme, [], None)
    assert motif and "ouvert" in motif


def test_garde_formatage_refuse_un_disque_encore_declare(etat):
    # sdc démonté mais toujours dans fstab : la ligne survivrait au formatage.
    devices = [replace(d, mountpoint="") if d.name == "sdc" else d for d in etat.devices]
    motif = montages.garde_formatage(devices, etat.extras, "sdc", etat.systeme,
                                     etat.fstab, None)
    assert motif and "déclaré au démarrage" in motif and "/mnt/donnees" in motif
    # Sans la ligne : autorisé.
    assert montages.garde_formatage(devices, etat.extras, "sdc", etat.systeme, [], None) is None


def test_garde_formatage_refuse_un_disque_dans_crypttab(etat):
    uuid = montages.luks_du_disque(etat.devices, "sdb")
    ligne = montages.parse_crypttab(f"sauvegardes UUID={uuid.upper()} /k luks,nofail")
    # Mapper fermé : on retire l'enfant `crypt` pour ne tester que crypttab.
    devices = [d for d in etat.devices if d.dtype != "crypt"]
    motif = montages.garde_formatage(devices, etat.extras, "sdb", etat.systeme, [], ligne)
    assert motif and "crypttab" in motif


# ------------------------------------------------------------------ commande
@pytest.mark.parametrize("chiffre", [False, True])
def test_commande_rejoue_la_garde_sur_le_serveur(chiffre):
    cmd = montages.build_formater_cmd("/dev/sdd", 53687091200, "SN 42", "films", chiffre)
    assert cmd.startswith("sudo sh -c ")
    script = shlex.split(cmd)[3]
    # Garde d'abord : identité (taille, série sans blancs), rien de monté ni d'ouvert.
    assert script.index("lsblk -dnbo SIZE") < script.index("wipefs")
    assert "53687091200" in script and "SN42" in script
    assert "MOUNTPOINT" in script and "grep -qx crypt" in script
    # Jamais -F, jamais dd ; wipefs avant le formatage.
    assert not re.search(r"mkfs\S*\s+(?:\S+\s+)*-F\b", script)
    assert " dd " not in script and "rm " not in script
    if chiffre:
        assert "cryptsetup luksFormat -q --type luks2 --label films --key-file=-" in script
        assert "mkfs" not in script
        assert script.index("wipefs -a \"$D\"") < script.index("luksFormat")
    else:
        assert "mkfs.ext4 -q -L films" in script
        assert script.index("wipefs -a \"$D\"") < script.index("mkfs.ext4")


@pytest.mark.parametrize("chiffre", [False, True])
def test_script_de_formatage_est_du_shell_valide(tmp_path, chiffre):
    cmd = montages.build_formater_cmd("/dev/sdd", 10, "", "films", chiffre)
    fichier = tmp_path / "s.sh"
    fichier.write_text(shlex.split(cmd)[3], encoding="utf-8")
    _verifier_syntaxe_sh(fichier)


def test_commande_refuse_une_mauvaise_etiquette():
    for mauvaise in ("", "a b", "x" * 17, "é", "a;b"):
        with pytest.raises(montages.ErreurMontage):
            montages.build_formater_cmd("/dev/sdd", 1, "", mauvaise, False)


def test_passphrase_jamais_dans_les_commandes_chiffrees():
    for cmd in (
        montages.build_formater_cmd("/dev/sdd", 1, "", "films", True),
        montages.build_ouvrir_chiffre_cmd("/dev/sdd", "donnees-films"),
    ):
        assert "--key-file=-" in cmd
    assert montages.build_fermer_chiffre_cmd("donnees-films") == (
        "sudo cryptsetup luksClose donnees-films")
    assert montages.build_mkfs_volume_cmd("donnees-films", "films") == (
        "sudo mkfs.ext4 -q -L films /dev/mapper/donnees-films")
    with pytest.raises(montages.ErreurMontage):
        montages.build_ouvrir_chiffre_cmd("/dev/sdd", "a b")


def test_toutes_les_commandes_d_ecriture_commencent_par_sudo():
    for cmd in (
        montages.build_formater_cmd("/dev/sdd", 1, "", "films", False),
        montages.build_formater_cmd("/dev/sdd", 1, "", "films", True),
        montages.build_ouvrir_chiffre_cmd("/dev/sdd", "donnees-films"),
        montages.build_fermer_chiffre_cmd("donnees-films"),
        montages.build_mkfs_volume_cmd("donnees-films", "films"),
    ):
        assert cmd.startswith("sudo "), cmd


def test_mapper_donnees_ne_prend_jamais_le_nom_de_la_sauvegarde():
    assert montages.mapper_donnees("films") == "donnees-films"
    assert montages.mapper_donnees("films", reserve="donnees-films") == "donnees-films-2"
    with pytest.raises(montages.ErreurMontage):
        montages.mapper_donnees("films/../x")


# --------------------------------------------- disques de données chiffrés
def test_disque_chiffre_de_donnees_n_est_plus_pris_pour_la_sauvegarde(etat):
    uuid = montages.luks_du_disque(etat.devices, "sdb")
    assert uuid == "99999999-8888-7777-6666-555555555555"
    # Par défaut, tout disque chiffré reste présumé « de sauvegarde ».
    assert "sdb" in montages.disques_sauvegarde(_config(), etat.devices)
    # Retenu comme disque de DONNÉES chiffré (lecture normalisée : casse, blancs).
    config = _config(disques_donnees_chiffres=[f"  {uuid.upper()} "])
    assert montages.est_donnees_chiffre(config, etat.devices, "sdb")
    assert "sdb" not in montages.disques_sauvegarde(config, etat.devices)
    # Mais le disque DÉSIGNÉ comme destination de sauvegarde le reste toujours.
    config = _config(disques_donnees_chiffres=[uuid], crypt_mapper="sauvegardes")
    assert "sdb" in montages.disques_sauvegarde(config, etat.devices)


def test_liste_des_disques_chiffres_sans_doublon():
    config = _config(disques_donnees_chiffres=["AAA", "bbb"])
    assert montages.ajouter_luks_donnees(config, " aaa ") == ["aaa", "bbb"]
    assert montages.ajouter_luks_donnees(_config(), "Ccc") == ["ccc"]
    assert montages.luks_donnees(_config(disques_donnees_chiffres="pas une liste")) == set()


def test_volume_chiffre_ouvert(etat):
    assert montages.volume_chiffre_ouvert(etat.devices, "sdb").name == "sauvegardes"
    assert montages.volume_chiffre_ouvert(etat.devices, "sdc") is None


def test_resume_contenu(etat):
    assert montages.resume_contenu(etat.devices, etat.extras, "sdd") == [
        "rien de reconnu (disque vierge)"]
    sdc = montages.resume_contenu(etat.devices, etat.extras, "sdc")
    assert sdc == ["/dev/sdc : ext4, étiquette « donnees »"]
    sda = montages.resume_contenu(etat.devices, etat.extras, "sda")
    assert sda[0] == "table de partitions GPT"


# ------------------------------------- corrections de la relecture (26/11/2026)
def test_mapper_donnees_evite_un_volume_deja_ouvert():
    """Deux disques à l'étiquette par défaut : le second ne doit pas viser le
    nom du premier, sinon `luksOpen` échoue juste après l'effacement."""
    assert montages.mapper_donnees("donnees", pris={"donnees-donnees"}) == "donnees-donnees-2"
    assert montages.mapper_donnees(
        "donnees", reserve="donnees-donnees-2",
        pris={"donnees-donnees", "donnees-donnees-3"}) == "donnees-donnees-4"


def test_mappers_ouverts(etat):
    assert montages.mappers_ouverts(etat.devices) == {"sauvegardes"}


def test_commande_verifie_que_le_nom_de_volume_est_libre_avant_d_effacer():
    cmd = montages.build_formater_cmd("/dev/sdd", 1, "", "films", True, "donnees-films")
    script = shlex.split(cmd)[3]
    assert "[ ! -e /dev/mapper/donnees-films ]" in script
    assert script.index("/dev/mapper/donnees-films") < script.index("wipefs")
    # En clair, aucun nom de volume en jeu.
    clair = shlex.split(montages.build_formater_cmd("/dev/sdd", 1, "", "films", False,
                                                    "donnees-films"))[3]
    assert "/dev/mapper" not in clair
    with pytest.raises(montages.ErreurMontage):
        montages.build_formater_cmd("/dev/sdd", 1, "", "films", True, "a b")


def test_commande_refuse_lvm_et_raid_sur_le_serveur(tmp_path):
    script = shlex.split(montages.build_formater_cmd("/dev/sdd", 1, "", "films", True,
                                                     "donnees-films"))[3]
    assert "grep -qvxE 'disk|part'" in script
    fichier = tmp_path / "s.sh"
    fichier.write_text(script, encoding="utf-8")
    _verifier_syntaxe_sh(fichier)


def test_garde_formatage_refuse_un_ensemble_lvm_actif(etat):
    lv = replace(next(d for d in etat.devices if d.name == "sdd"),
                 name="vg-data", dtype="lvm", pkname="sdd")
    motif = montages.garde_formatage(etat.devices + [lv], etat.extras, "sdd",
                                     etat.systeme, [], None)
    assert motif and "LVM" in motif


@pytest.mark.parametrize("source", [
    "UUID={uuid}", "/dev/disk/by-uuid/{uuid}", "/dev/sdb", '"UUID={UUID}"',
])
def test_garde_crypttab_toutes_les_ecritures(etat, source):
    uuid = montages.luks_du_disque(etat.devices, "sdb")
    ligne = montages.parse_crypttab(
        f"x {source.format(uuid=uuid, UUID=uuid.upper())} none luks")
    devices = [d for d in etat.devices if d.dtype != "crypt"]
    motif = montages.garde_formatage(devices, etat.extras, "sdb", etat.systeme, [], ligne)
    assert motif and "crypttab" in motif


def test_disque_chiffre_verrouille_montre_les_lignes_orphelines(etat):
    """Verrouillé, l'intérieur est invisible : une ligne `UUID=` qui le vise
    ressemble à celle d'un disque débranché. Elle doit être montrée."""
    fstab = montages.parse_fstab(
        "UUID=4e2d8c1a-7b3f-4a90-8e15-2c6f0b9d3a71 /mnt/films ext4 defaults,nofail 0 2\n")
    verrouille = [d for d in etat.devices if d.dtype != "crypt"]
    douteuses = montages.lignes_peut_etre_du_disque(verrouille, etat.extras, "sdb", fstab)
    assert [l.point for l in douteuses] == ["/mnt/films"]
    # Disque en clair, ou chiffré mais ouvert : rien de douteux (la garde voit tout).
    assert montages.lignes_peut_etre_du_disque(verrouille, etat.extras, "sdd", fstab) == []
    assert montages.lignes_peut_etre_du_disque(etat.devices, etat.extras, "sdb", fstab) == []
