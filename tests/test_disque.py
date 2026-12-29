"""Tests de la brique 10 (Disque de sauvegarde chiffré) — logique pure, sans Qt.

Couvre : parsing `lsblk`/`findmnt`, identification du disque système, filtrage
des candidats externes, détection chiffré/monté, construction des commandes (avec
passphrase HORS de la ligne de commande), garde de préparation et destination
effective consommée par la brique 04.

Importer `modules.disque` charge PySide6 mais n'instancie aucun widget.
"""
import os

from core.backup_storage import AVERTISSEMENT_DISQUE_CLAIR as AVERT_CLAIR
from modules.disque import (
    Destination,
    build_chown_mount_cmd,
    build_findmnt_root_cmd,
    build_isluks_cmd,
    build_luksclose_cmd,
    build_luksformat_cmd,
    build_luksopen_cmd,
    build_luksuuid_cmd,
    build_lsblk_cmd,
    build_mkdir_cmd,
    build_mkfs_cmd,
    build_mount_cmd,
    build_mount_for_user_cmd,
    build_mount_target_free_cmd,
    build_mounted_source_check_cmd,
    build_remount_for_user_cmd,
    build_mountpoint_cmd,
    build_safe_umount_cmd,
    build_umount_cmd,
    destination_sauvegarde,
    destination_externe_visible,
    disk_candidates,
    disk_mount_source,
    disk_mountpoint,
    descendants,
    disk_of,
    external_disk_candidates,
    first_partition,
    is_disk_encrypted,
    is_disk_mounted,
    mapper_path,
    necessite_chown_apres_montage,
    opened_mapper_for_disk,
    parse_findmnt_source,
    parse_lsblk,
    prepare_guard,
    system_disk_name,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _load(name: str) -> str:
    with open(os.path.join(_FIXTURES, name), "r", encoding="utf-8") as fh:
        return fh.read()


class _FakeConfig:
    """Config minimale (juste `.get`) pour tester `destination_sauvegarde`."""

    def __init__(self, **values):
        self._values = {
            "backup_target": "interne",
            "backup_target_chiffre": False,
            "backup_target_source": "",
            "crypt_mount": "/mnt/sauvegardes",
            "backup_dir": "/srv/backups",
        }
        self._values.update(values)

    def get(self, key):
        return self._values[key]


# --------------------------------------------------------------- parsing lsblk
def test_parse_lsblk_lit_tous_les_peripheriques_et_les_champs():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    noms = {d.name for d in devices}
    assert {"sda", "sda1", "sda2", "sdb", "sdb1", "sdc", "sdc1"} <= noms
    sdb = next(d for d in devices if d.name == "sdb")
    assert sdb.dtype == "disk"
    assert sdb.tran == "usb"
    assert sdb.rm is True
    assert sdb.model == "Seagate Expansion"      # modèle avec espace bien parsé
    assert sdb.size == 2000398934016


def test_parse_lsblk_modele_avec_espaces():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    sda = next(d for d in devices if d.name == "sda")
    assert sda.model == "Samsung SSD 860 EVO"


def test_parse_findmnt_source():
    assert parse_findmnt_source(_load("findmnt_root.txt")) == "/dev/sda2"


# ----------------------------------------------------- disque système / parenté
def test_disk_of_remonte_partition_vers_disque():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    assert disk_of(devices, "sdc1") == "sdc"
    assert disk_of(devices, "/dev/sda2") == "sda"


def test_system_disk_name_est_sda():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    root = parse_findmnt_source(_load("findmnt_root.txt"))
    assert system_disk_name(devices, root) == "sda"


# ------------------------------------------------------------------ candidats
def test_disk_candidates_exclut_le_disque_systeme():
    # sdd = disque interne (SATA, non amovible) : candidat comme sdb/sdc,
    # seul le disque système (sda) est exclu.
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    system = system_disk_name(devices, parse_findmnt_source(_load("findmnt_root.txt")))
    noms = {d.name for d in disk_candidates(devices, system)}
    assert noms == {"sdb", "sdc", "sdd"}
    assert "sda" not in noms


def test_candidats_transport_ne_gardent_que_les_supports_externes():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    system = system_disk_name(devices, "/dev/sda2")
    assert {d.name for d in external_disk_candidates(devices, system)} == {"sdb", "sdc"}


# --------------------------------------------------------------- état des disques
def test_detection_chiffre():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    assert is_disk_encrypted(devices, "sdc") is True     # sdc1 = crypto_LUKS
    assert is_disk_encrypted(devices, "sdb") is False


def test_detection_monte():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    assert is_disk_mounted(devices, "sda") is True        # sda2 monté sur /
    assert is_disk_mounted(devices, "sdb") is False
    assert is_disk_mounted(devices, "sdc") is False


def test_detection_chiffre_disque_entier_sans_partition():
    # L'appli chiffre le disque ENTIER (luksFormat sur dev.path, pas de table
    # de partitions) : FSTYPE=crypto_LUKS se retrouve sur le disque lui-même,
    # pas sur une partition. Cas raté avant la correction du 25/08/2026.
    lignes = _load("lsblk_disques.txt").replace(
        'NAME="sdd" PKNAME="" TYPE="disk" SIZE="4000787030016" RM="0" HOTPLUG="0" TRAN="sata" FSTYPE="" MOUNTPOINT="" MODEL="WD Red Plus 4To" SERIAL="WD-WCC7K1234567" UUID=""',
        'NAME="sdd" PKNAME="" TYPE="disk" SIZE="4000787030016" RM="0" HOTPLUG="0" TRAN="sata" FSTYPE="crypto_LUKS" MOUNTPOINT="" MODEL="WD Red Plus 4To" SERIAL="WD-WCC7K1234567" UUID=""',
    )
    devices = parse_lsblk(lignes)
    assert is_disk_encrypted(devices, "sdd") is True


def test_first_partition():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    part = first_partition(devices, "sdc")
    assert part is not None and part.name == "sdc1"


def test_source_a_monter_prend_la_partition_puis_le_disque_entier():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    assert disk_mount_source(devices, "sdb").path == "/dev/sdb1"
    assert disk_mount_source(devices, "sdd").path == "/dev/sdd"


def test_point_de_montage_retrouve_sur_une_partition():
    lignes = _load("lsblk_disques.txt").replace(
        'NAME="sdb1" PKNAME="sdb" TYPE="part" SIZE="2000397868032" RM="1" HOTPLUG="1" TRAN="usb" FSTYPE="ext4" MOUNTPOINT=""',
        'NAME="sdb1" PKNAME="sdb" TYPE="part" SIZE="2000397868032" RM="1" HOTPLUG="1" TRAN="usb" FSTYPE="ext4" MOUNTPOINT="/media/cle"',
    )
    assert disk_mountpoint(parse_lsblk(lignes), "sdb") == "/media/cle"


def test_mapper_deja_ouvert_est_reutilise_seulement_pour_son_disque():
    lignes = _load("lsblk_disques.txt") + (
        '\nNAME="sauvegardes" PKNAME="sdc1" TYPE="crypt" SIZE="1000203000000" '
        'RM="0" HOTPLUG="0" TRAN="" FSTYPE="ext4" MOUNTPOINT="" '
        'MODEL="" SERIAL="" UUID=""\n'
    )
    devices = parse_lsblk(lignes)
    mapper = opened_mapper_for_disk(devices, "sdc", "sauvegardes")
    assert mapper is not None and mapper.name == "sauvegardes"
    assert opened_mapper_for_disk(devices, "sdb", "sauvegardes") is None
    assert opened_mapper_for_disk(devices, "sdc", "autre") is None


# ----------------------------------------------------- garde de préparation
def test_prepare_guard_refuse_le_disque_systeme():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    system = system_disk_name(devices, "/dev/sda2")
    assert prepare_guard(devices, "sda", system) is not None


def test_prepare_guard_ok_sur_disque_externe_libre():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    system = system_disk_name(devices, "/dev/sda2")
    assert prepare_guard(devices, "sdb", system) is None
    assert prepare_guard(devices, "sdc", system) is None


def test_prepare_guard_ok_sur_disque_interne_non_systeme():
    # sdd = disque interne (SATA) libre, non système : autorisé au même titre
    # qu'un disque externe (ajout du 20/08/2026).
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    system = system_disk_name(devices, "/dev/sda2")
    assert prepare_guard(devices, "sdd", system) is None


def test_prepare_guard_refuse_un_disque_monte():
    # sdb1 monté → on ne doit pas pouvoir préparer sdb.
    lignes = _load("lsblk_disques.txt").replace(
        'NAME="sdb1" PKNAME="sdb" TYPE="part" SIZE="2000397868032" RM="1" HOTPLUG="1" TRAN="usb" FSTYPE="ext4" MOUNTPOINT=""',
        'NAME="sdb1" PKNAME="sdb" TYPE="part" SIZE="2000397868032" RM="1" HOTPLUG="1" TRAN="usb" FSTYPE="ext4" MOUNTPOINT="/mnt/x"',
    )
    devices = parse_lsblk(lignes)
    system = system_disk_name(devices, "/dev/sda2")
    assert is_disk_mounted(devices, "sdb") is True
    assert prepare_guard(devices, "sdb", system) is not None


# ----------------------------------------------- construction des commandes
def test_commandes_construites_correctement():
    assert build_lsblk_cmd().startswith("lsblk -b -P -o ")
    assert build_luksformat_cmd("/dev/sdb") == (
        "sudo cryptsetup luksFormat -q --key-file=- /dev/sdb"
    )
    assert build_luksopen_cmd("/dev/sdb1", "sauvegardes") == (
        "sudo cryptsetup luksOpen --key-file=- /dev/sdb1 sauvegardes"
    )
    assert build_luksclose_cmd("sauvegardes") == "sudo cryptsetup luksClose sauvegardes"
    assert mapper_path("sauvegardes") == "/dev/mapper/sauvegardes"
    assert build_mount_cmd("/dev/mapper/sauvegardes", "/mnt/sauvegardes") == (
        "sudo mount /dev/mapper/sauvegardes /mnt/sauvegardes"
    )
    assert build_mount_for_user_cmd("/dev/sdb1", "/mnt/transport", "exfat") == (
        "sudo mount -o uid=$(id -u),gid=$(id -g),umask=0077 /dev/sdb1 /mnt/transport"
    )
    assert build_mount_for_user_cmd("/dev/sdb1", "/mnt/transport", "ext4") == (
        "sudo mount /dev/sdb1 /mnt/transport"
    )
    assert build_umount_cmd("/mnt/sauvegardes") == "sudo umount /mnt/sauvegardes"
    safe = build_safe_umount_cmd("/dev/sdb1", "/mnt/transport")
    assert safe.startswith("sudo sh -c ")
    assert "findmnt" in safe and "umount" in safe and "/dev/sdb1" in safe
    assert build_mountpoint_cmd("/mnt/sauvegardes") == "mountpoint -q /mnt/sauvegardes"
    assert "déjà occupé" in build_mount_target_free_cmd("/mnt/transport")
    assert "/dev/sdb1" in build_mounted_source_check_cmd(
        "/dev/sdb1", "/mnt/transport"
    )
    remount = build_remount_for_user_cmd("/dev/sdb1", "/mnt/transport", "exfat")
    assert remount and "remount" in remount and "umask=0077" in remount
    assert build_remount_for_user_cmd("/dev/sdb1", "/mnt/transport", "ext4") is None
    assert build_chown_mount_cmd("/mnt/sauvegardes", "yannis") == (
        "sudo chown yannis /mnt/sauvegardes"
    )


def test_necessite_chown_apres_montage_selon_le_systeme_de_fichiers():
    """ext4/xfs/btrfs gardent leur propriété SUR DISQUE (root:root après `mkfs`) :
    seul un `chown` la corrige. FAT/exFAT/NTFS n'ont pas cette notion — déjà
    réglés par les options `uid=`/`gid=` du montage (`build_mount_for_user_cmd`)."""
    for fstype in ("ext4", "xfs", "btrfs", ""):
        assert necessite_chown_apres_montage(fstype) is True
    for fstype in ("vfat", "exFAT", "NTFS", "ntfs3", "fuseblk"):
        assert necessite_chown_apres_montage(fstype) is False


def test_chemin_d_un_mapper_crypt_passe_par_dev_mapper():
    devices = parse_lsblk(
        'NAME="sauvegardes" PKNAME="sdb1" TYPE="crypt" SIZE="1000" '
        'RM="0" HOTPLUG="0" TRAN="" FSTYPE="ext4" '
        'MOUNTPOINT="/mnt/sauvegardes" MODEL="" SERIAL="" UUID="u"'
    )
    assert devices[0].path == "/dev/mapper/sauvegardes"


# Compte non-root (mécanisme du 26/07/2026) : tout ce qui touche aux
# périphériques bloc exige root, tout ce qui les LIT s'en passe. Se tromper
# d'un côté casse la page, de l'autre fait surgir une demande de mot de passe
# à chaque scan de disques.
def test_les_gestes_sur_le_disque_portent_sudo():
    for cmd in (
        build_luksformat_cmd("/dev/sdb"),
        build_luksopen_cmd("/dev/sdb1", "m"),
        build_luksclose_cmd("m"),
        build_luksuuid_cmd("/dev/sdb"),
        build_isluks_cmd("/dev/sdb1"),
        build_mkfs_cmd("m"),
        build_mkdir_cmd("/mnt/sauvegardes"),
        build_mount_cmd("/dev/mapper/m", "/mnt/sauvegardes"),
        build_mount_for_user_cmd("/dev/sdb1", "/mnt/transport", "exfat"),
        build_remount_for_user_cmd("/dev/sdb1", "/mnt/transport", "exfat"),
        build_safe_umount_cmd("/dev/sdb1", "/mnt/transport"),
        build_umount_cmd("/mnt/sauvegardes"),
        build_chown_mount_cmd("/mnt/sauvegardes", "yannis"),
    ):
        assert cmd.startswith("sudo "), cmd
        # Un seul `sudo` : `preparer_sudo` ne réécrit que celui de tête.
        assert cmd.count("sudo ") == 1, cmd


def test_les_lectures_restent_sans_sudo():
    """`mountpoint` sert aussi de garde dans le script cron de la brique 15,
    qui n'a pas de terminal : un `sudo` l'y bloquerait sur l'invite."""
    for cmd in (build_lsblk_cmd(), build_findmnt_root_cmd(),
                build_mountpoint_cmd("/mnt/sauvegardes")):
        assert not cmd.startswith("sudo")


def test_passphrase_absente_des_commandes():
    # La passphrase passe par stdin (--key-file=-) : elle ne doit JAMAIS apparaître
    # dans la ligne de commande (donc ni au journal ni dans `ps`).
    secret = "ma-passphrase-secrete"
    for cmd in (build_luksformat_cmd("/dev/sdb"), build_luksopen_cmd("/dev/sdb1", "m")):
        assert secret not in cmd
        assert "--key-file=-" in cmd


# ------------------------------------------------- destination (intégration 04)
def test_destination_interne():
    dest = destination_sauvegarde(_FakeConfig())
    assert dest == Destination("/srv/backups", "interne", None, None)


def test_destination_externe_chiffre():
    dest = destination_sauvegarde(
        _FakeConfig(backup_target="disque_externe", backup_target_chiffre=True)
    )
    assert dest.dir == "/mnt/sauvegardes"
    assert dest.kind == "externe_chiffre"
    assert dest.avert is None
    assert dest.check_cmd == "mountpoint -q /mnt/sauvegardes"


def test_destination_externe_clair_avertit():
    dest = destination_sauvegarde(
        _FakeConfig(backup_target="disque_externe", backup_target_chiffre=False)
    )
    assert dest.kind == "externe_clair"
    assert dest.avert == AVERT_CLAIR
    assert dest.check_cmd == "mountpoint -q /mnt/sauvegardes"


def test_destination_visible_reconnait_un_uuid_stable():
    devices = parse_lsblk(
        'NAME="sdb1" PKNAME="sdb" TYPE="part" SIZE="1000" RM="1" '
        'HOTPLUG="1" TRAN="usb" FSTYPE="exfat" MOUNTPOINT="/mnt/sauvegardes" '
        'MODEL="" SERIAL="" UUID="ABC-123"'
    )
    config = _FakeConfig(
        backup_target="disque_externe",
        backup_target_source="/dev/disk/by-uuid/ABC-123",
    )
    assert destination_externe_visible(config, devices)
    config._values["backup_target_source"] = "/dev/disk/by-uuid/AUTRE"
    assert not destination_externe_visible(config, devices)


# ---------------------------------------------- corrections du 29/09/2026
def _disque(**kw):
    from modules.disque import Device

    base = dict(name="sdb", pkname="", dtype="disk", size=1000204886016, rm=False,
                hotplug=True, tran="usb", fstype="", mountpoint="",
                model="WD Elements", serial="WX12 3456", uuid="")
    base.update(kw)
    return Device(**base)


def test_garde_identite_verifie_taille_serie_et_montage():
    from modules.disque import build_garde_identite_disque_cmd

    cmd = build_garde_identite_disque_cmd(_disque())
    # Sans sudo en tête : lsblk répond en simple utilisateur.
    assert cmd.startswith("sh -c ")
    assert "lsblk -dnbo SIZE /dev/sdb" in cmd
    assert "1000204886016" in cmd
    # Série comparée sans espaces (lsblk et `tr -d " "` des deux côtés).
    assert "lsblk -dno SERIAL /dev/sdb" in cmd and "WX123456" in cmd
    assert "lsblk -nro MOUNTPOINT /dev/sdb" in cmd
    assert "sudo" not in cmd


def test_garde_identite_sans_numero_de_serie():
    # Certains adaptateurs USB n'exposent pas de série : taille + montage seuls.
    from modules.disque import build_garde_identite_disque_cmd

    cmd = build_garde_identite_disque_cmd(_disque(serial=""))
    assert "SERIAL" not in cmd
    assert "lsblk -dnbo SIZE /dev/sdb" in cmd
    assert "MOUNTPOINT" in cmd


def test_garde_identite_chemin_cite():
    import shlex

    from modules.disque import build_garde_identite_disque_cmd

    cmd = build_garde_identite_disque_cmd(_disque(name="sd b"))
    script = shlex.split(cmd)[2]
    assert "'/dev/sd b'" in script


def test_rsync_manuel_delai_couvre_une_grosse_copie():
    from modules import disque

    assert disque._TIMEOUT_RSYNC >= 3600


def test_system_disk_name_source_findmnt_inhabituelle():
    """26/11/2026 : « /dev/root », sous-volume btrfs ou lien by-uuid — le
    disque système se retrouve par le montage « / » que lsblk montre."""
    lsblk = (
        'NAME="mmcblk0" PKNAME="" TYPE="disk" SIZE="64" MOUNTPOINT=""\n'
        'NAME="mmcblk0p2" PKNAME="mmcblk0" TYPE="part" SIZE="60" MOUNTPOINT="/"\n'
        'NAME="sdb" PKNAME="" TYPE="disk" SIZE="500" MOUNTPOINT=""\n'
    )
    devices = parse_lsblk(lsblk)
    assert system_disk_name(devices, "/dev/root") == "mmcblk0"
    assert system_disk_name(devices, "/dev/mmcblk0p2[/@]") == "mmcblk0"
    assert system_disk_name(devices, "/dev/disk/by-uuid/1234") == "mmcblk0"
    # Rien de monté sur « / » : inconnu (les gestes restent grisés).
    sans_racine = parse_lsblk(lsblk.replace('MOUNTPOINT="/"', 'MOUNTPOINT=""'))
    assert system_disk_name(sans_racine, "/dev/root") is None


def test_disque_systeme_chiffre_sous_lvm():
    """26/11/2026 (serveur de Yannis) : « / » sur un LVM posé sur un volume
    chiffré. lsblk donne le parent du LVM par son nom NOYAU (dm-0), pas par
    son nom de mapper : la chaîne se reconstruit grâce à KNAME."""
    lsblk = (
        'NAME="nvme0n1" PKNAME="" TYPE="disk" SIZE="512110190592" MOUNTPOINT="" KNAME="nvme0n1"\n'
        'NAME="nvme0n1p1" PKNAME="nvme0n1" TYPE="part" SIZE="1" MOUNTPOINT="/boot/efi" KNAME="nvme0n1p1"\n'
        'NAME="nvme0n1p3" PKNAME="nvme0n1" TYPE="part" SIZE="1" FSTYPE="crypto_LUKS" MOUNTPOINT="" KNAME="nvme0n1p3"\n'
        'NAME="dm_crypt-0" PKNAME="nvme0n1p3" TYPE="crypt" SIZE="1" FSTYPE="LVM2_member" MOUNTPOINT="" KNAME="dm-0"\n'
        'NAME="ubuntu--vg-ubuntu--lv" PKNAME="dm-0" TYPE="lvm" SIZE="1" MOUNTPOINT="/" KNAME="dm-1"\n'
        'NAME="sda" PKNAME="" TYPE="disk" SIZE="1" MOUNTPOINT="" KNAME="sda"\n'
    )
    devices = parse_lsblk(lsblk)
    assert system_disk_name(devices, "/dev/mapper/ubuntu--vg-ubuntu--lv") == "nvme0n1"
    assert disk_of(devices, "ubuntu--vg-ubuntu--lv") == "nvme0n1"
    assert "ubuntu--vg-ubuntu--lv" in {d.name for d in descendants(devices, "nvme0n1")}
