"""Parts du camembert d'un disque (core.montages.parts_camembert) — sans Qt."""
import os

from core import montages
from core.montages import GENRE_NON_ALLOUE, PartCamembert, parts_camembert
from modules.disque import parse_lsblk

_FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures")


def _lire(nom):
    with open(os.path.join(_FIXTURES, nom), encoding="utf-8") as f:
        return f.read()


def _contexte():
    devices = parse_lsblk(_lire("lsblk_montages.txt"))
    df = montages.parse_df(_lire("df_montages.txt"))
    return devices, df


def test_disque_systeme_une_part_par_partition_avec_occupation():
    devices, df = _contexte()
    parts = parts_camembert(devices, df, "sda")
    assert [p.libelle for p in parts] == ["/boot/efi", "/"]
    racine = parts[1]
    assert racine.taille == 49900683264
    # 46 482 735 104 / 48 420 556 800 de la partition (≈ 96 %, comme le
    # Tableau de bord de la démo).
    assert racine.pourcentage == 96
    # Pas d'espace non alloué notable sur ce disque.
    assert all(p.genre != GENRE_NON_ALLOUE for p in parts)


def test_disque_chiffre_sans_partition_pris_par_son_mapper():
    devices, df = _contexte()
    parts = parts_camembert(devices, df, "sdb")
    assert len(parts) == 1
    assert parts[0].libelle == "/mnt/sauvegardes"
    assert parts[0].pourcentage == 31


def test_disque_vierge_tout_non_alloue():
    devices, df = _contexte()
    parts = parts_camembert(devices, df, "sdd")
    assert parts == [PartCamembert("Non alloué", 53687091200, None, GENRE_NON_ALLOUE)]


def test_partition_non_montee_et_espace_non_alloue():
    lignes = (
        'NAME="sde" PKNAME="" TYPE="disk" SIZE="1000" RM="0" HOTPLUG="0" TRAN="" '
        'FSTYPE="" MOUNTPOINT="" MODEL="" SERIAL="" UUID=""\n'
        'NAME="sde1" PKNAME="sde" TYPE="part" SIZE="600" RM="0" HOTPLUG="0" TRAN="" '
        'FSTYPE="ext4" MOUNTPOINT="" MODEL="" SERIAL="" UUID="u"\n'
        'NAME="sde2" PKNAME="sde" TYPE="part" SIZE="100" RM="0" HOTPLUG="0" TRAN="" '
        'FSTYPE="swap" MOUNTPOINT="[SWAP]" MODEL="" SERIAL="" UUID="v"\n'
    )
    parts = parts_camembert(parse_lsblk(lignes), {}, "sde")
    assert [(p.libelle, p.taille, p.utilise) for p in parts] == [
        ("sde1 (non montée)", 600, None),
        ("swap", 100, None),
        ("Non alloué", 300, None),
    ]


def test_disque_inconnu_ou_vide():
    devices, df = _contexte()
    assert parts_camembert(devices, df, "absent") == []
