"""Noms du disque et du dossier de sauvegarde : une seule source (12/12/2026).

Le point de montage, le nom du volume chiffré et l'étiquette se lisent tous par
`noms_disque_sauvegarde` ; un disque déjà en service sous d'autres noms se voit
proposer de les reprendre (`noms_a_reprendre`) ; les jetons et lectures de
dossier suivent la destination EFFECTIVE. Logique pure, sans Qt.
"""
from core import montages
from core.backup_storage import (
    MAPPER_SAUVEGARDE_DEFAUT,
    POINT_SAUVEGARDE_DEFAUT,
    destination_sauvegarde,
    noms_disque_sauvegarde,
)
from modules.disque import Device


def _config(**valeurs):
    base = {"backup_target": "disque_externe", "crypt_mount": "/mnt/sauvegardes",
            "crypt_mapper": "sauvegardes", "backup_target_source": "",
            "backup_target_chiffre": False, "crypt_luks_uuid": "",
            "backup_dir": "/srv/backups", "stacks_dir": "/opt/stacks"}
    base.update(valeurs)

    class Config:
        def get(self, cle):
            if cle not in base:
                raise KeyError(cle)
            return base[cle]
    return Config()


def _dev(name, dtype="disk", pkname="", fstype="", mountpoint="", uuid=""):
    return Device(name=name, pkname=pkname, dtype=dtype, size=10**11, rm=False,
                  hotplug=False, tran="", fstype=fstype, mountpoint=mountpoint,
                  model="", serial="", uuid=uuid)


SYSTEME = [_dev("sda"), _dev("sda2", "part", "sda", "ext4", "/")]


# ------------------------------------------------------------ source unique
def test_noms_par_defaut_si_reglages_absents_ou_vides():
    class Vide:
        def get(self, cle):
            raise KeyError(cle)
    for config in (Vide(), _config(crypt_mount="", crypt_mapper="  ")):
        noms = noms_disque_sauvegarde(config)
        assert noms.point == POINT_SAUVEGARDE_DEFAUT
        assert noms.mapper == MAPPER_SAUVEGARDE_DEFAUT
        assert noms.etiquette == "sauvegardes"


def test_noms_normalises():
    noms = noms_disque_sauvegarde(_config(crypt_mount=" /mnt/backup/ ",
                                          crypt_mapper="/dev/mapper/backup"))
    assert (noms.point, noms.mapper, noms.chemin_mapper) == (
        "/mnt/backup", "backup", "/dev/mapper/backup")
    # Étiquette ext4 : 16 caractères au plus, tirée du nom du volume.
    assert noms_disque_sauvegarde(
        _config(crypt_mapper="luks-0123456789abcdef")).etiquette == "luks-0123456789a"


def test_destination_suit_les_noms_repris():
    config = _config(crypt_mount="/mnt/backup/", backup_target_chiffre=True,
                     crypt_mapper="backup")
    dest = destination_sauvegarde(config)
    assert dest.dir == "/mnt/backup"
    assert "/dev/mapper/backup" in dest.check_cmd


def test_profil_par_defaut_reprend_les_constantes():
    from core.profils import PROFIL_DEFAULTS
    assert PROFIL_DEFAULTS["crypt_mount"] == POINT_SAUVEGARDE_DEFAUT
    assert PROFIL_DEFAULTS["crypt_mapper"] == MAPPER_SAUVEGARDE_DEFAUT


# ------------------------------------------------------- reprise des noms
def test_rien_a_reprendre_si_memes_noms_ou_disque_ferme():
    meme = SYSTEME + [_dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
                      _dev("sauvegardes", "crypt", "sdb", "ext4", "/mnt/sauvegardes")]
    assert montages.noms_a_reprendre(_config(), meme, "sdb") is None
    ferme = SYSTEME + [_dev("sdb", fstype="crypto_LUKS", uuid="L-1")]
    assert montages.noms_a_reprendre(_config(), ferme, "sdb") is None
    clair_non_monte = SYSTEME + [_dev("sdc", fstype="ext4", uuid="u")]
    assert montages.noms_a_reprendre(_config(), clair_non_monte, "sdc") is None


def test_chiffre_ouvert_sous_un_autre_nom_et_ailleurs():
    devices = SYSTEME + [_dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
                         _dev("backup", "crypt", "sdb", "ext4", "/mnt/backup/")]
    reprise = montages.noms_a_reprendre(_config(), devices, "sdb")
    assert reprise == montages.NomsRepris("backup", "/mnt/backup", "")


def test_chiffre_ouvert_sous_un_autre_nom_non_monte():
    devices = SYSTEME + [_dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
                         _dev("luks-1234", "crypt", "sdb", "ext4", "")]
    reprise = montages.noms_a_reprendre(_config(), devices, "sdb")
    assert (reprise.mapper, reprise.point, reprise.motif) == ("luks-1234", "", "")


def test_clair_monte_ailleurs():
    devices = SYSTEME + [_dev("sdc", fstype="ext4", mountpoint="/srv/backup-disk", uuid="u")]
    reprise = montages.noms_a_reprendre(_config(), devices, "sdc")
    assert (reprise.mapper, reprise.point, reprise.motif) == ("", "/srv/backup-disk", "")


def test_point_hors_mnt_srv_ou_sur_un_dossier_reserve_refuse():
    hors = SYSTEME + [_dev("sdc", fstype="ext4", mountpoint="/media/usb", uuid="u")]
    reprise = montages.noms_a_reprendre(_config(), hors, "sdc")
    assert reprise.point == "/media/usb" and "/mnt/" in reprise.motif
    applis = SYSTEME + [_dev("sdc", fstype="ext4", mountpoint="/srv/stacks", uuid="u")]
    reprise = montages.noms_a_reprendre(_config(), applis, "sdc", ["/srv/stacks"])
    assert "recouvrirait" in reprise.motif


def test_plusieurs_volumes_montes_rien_de_sur():
    devices = SYSTEME + [_dev("sdc"),
                         _dev("sdc1", "part", "sdc", "ext4", "/mnt/a", "u1"),
                         _dev("sdc2", "part", "sdc", "ext4", "/mnt/b", "u2")]
    assert montages.noms_a_reprendre(_config(), devices, "sdc") is None


def test_voyant_demarrage_suit_le_nom_repris():
    """Après reprise, une ligne crypttab au nom du serveur n'est plus « un autre
    disque » : c'est la déclaration de CE disque."""
    devices = SYSTEME + [_dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
                         _dev("backup", "crypt", "sdb", "ext4", "/mnt/backup", "F-1")]
    config = _config(crypt_mapper="backup", crypt_mount="/mnt/backup",
                     backup_target_chiffre=True, crypt_luks_uuid="L-1",
                     backup_target_source="/dev/mapper/backup")
    assert montages.disque_sauvegarde_configure(config, devices) == "sdb"


# ------------------------------------------- lectures du dossier effectif
def test_jeton_des_fiches_suit_la_destination_effective():
    import diagnostics
    jetons = diagnostics.jetons(_config(crypt_mount="/mnt/backup"))
    assert jetons[diagnostics.JETON_BACKUP] == "/mnt/backup"
    jetons = diagnostics.jetons(_config(backup_target="interne"))
    assert jetons[diagnostics.JETON_BACKUP] == "/srv/backups"


def test_diagnostic_des_reglages_sans_nom_interne():
    from ui.main_window import format_diagnostic, parse_diagnostic
    diag = parse_diagnostic("UNAME|Linux\nDOCKER|Docker version 27\nSTACKS|1\nBACKUP|0\n")
    texte = format_diagnostic(diag, "/opt/stacks", "/mnt/sauvegardes", "Disque de sauvegarde")
    assert "backup_dir" not in texte and "stacks_dir" not in texte
    assert "Disque de sauvegarde /mnt/sauvegardes : absent" in texte



# ------------------------------------------- relecture du 12/12/2026
def test_disque_de_donnees_chiffre_jamais_propose():
    """Un disque chiffré COMME DISQUE DE DONNÉES par l'onglet Disques, ouvert
    sous un autre nom : pas de « Retenir ces noms ? »."""
    devices = SYSTEME + [_dev("sdb", fstype="crypto_LUKS", uuid="L-DATA"),
                         _dev("donnees", "crypt", "sdb", "ext4", "")]
    config = _config(disques_donnees_chiffres=["l-data"])
    assert montages.noms_a_reprendre(config, devices, "sdb") is None


def test_points_donnees_declares_par_l_appli():
    texte = (
        "UUID=a / ext4 defaults 0 1\n"
        "# Disque de données — ajouté par Gestionnaire Serveur le 01/12/2026\n"
        "UUID=b  /mnt/films\\040hd  ext4  defaults,nofail  0  2\n"
        "# Disque de sauvegarde — ajouté par Gestionnaire Serveur le 01/12/2026\n"
        "UUID=c  /mnt/backup  ext4  defaults,nofail  0  2\n"
    )
    assert montages.points_donnees_declares(texte) == {"/mnt/films hd"}
    devices = SYSTEME + [_dev("sdc", fstype="ext4", mountpoint="/mnt/films hd", uuid="b")]
    assert montages.noms_a_reprendre(
        _config(), devices, "sdc", points_donnees={"/mnt/films hd"}) is None


def test_point_repris_ne_recouvre_pas_un_autre_disque():
    devices = SYSTEME + [
        _dev("sdc", fstype="ext4", mountpoint="/mnt/donnees", uuid="d"),
        _dev("sdd", fstype="ext4", mountpoint="/mnt/donnees/sauv", uuid="s"),
    ]
    reprise = montages.noms_a_reprendre(_config(), devices, "sdd", disque_systeme="sda")
    assert reprise.point == "/mnt/donnees/sauv" and "recouvrirait" in reprise.motif
    # Le disque système n'est pas compté (/srv peut y être une partition).
    systeme_srv = [_dev("sda"), _dev("sda2", "part", "sda", "ext4", "/"),
                   _dev("sda3", "part", "sda", "ext4", "/srv/data")]
    devices = systeme_srv + [_dev("sdd", fstype="ext4", mountpoint="/srv/data/sauv", uuid="s")]
    reprise = montages.noms_a_reprendre(_config(), devices, "sdd", disque_systeme="sda")
    assert reprise.motif == ""


def test_crypttab_source_non_identifiable_refusee():
    """PARTUUID, by-id… : l'appli ne sait pas dire si ce disque est absent,
    elle ne commente donc pas sa ligne d'office."""
    for source in ("PARTUUID=1234-01", "/dev/disk/by-id/usb-Disque-0:0-part1",
                   "PARTLABEL=sauv", "LABEL=sauv"):
        lignes = montages.parse_crypttab(f"sauvegardes {source} none luks\n")
        analyse = montages.analyser_crypttab_ouverture(
            lignes, "sauvegardes", "L-1", ["/dev/sdb"], "/etc/cryptsetup-keys.d/s.key",
            {"uuid=l-1", "/dev/sdb"})
        assert analyse.refus and "« # »" in analyse.refus, source
    # Une ligne UUID d'un disque absent reste remplacée (comportement voulu).
    lignes = montages.parse_crypttab("sauvegardes UUID=ancien none luks\n")
    analyse = montages.analyser_crypttab_ouverture(
        lignes, "sauvegardes", "L-1", ["/dev/sdb"], "k", {"uuid=l-1"})
    assert not analyse.refus and len(analyse.remplacer) == 1


def _etat(crypttab, fstab, devices=None):
    devices = devices or (SYSTEME + [
        _dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
        _dev("sauvegardes", "crypt", "sdb", "ext4", "/mnt/sauvegardes", "F-1")])
    config = _config(backup_target_chiffre=True, crypt_luks_uuid="L-1",
                     backup_target_source="/dev/mapper/sauvegardes")
    return montages.etat_demarrage_sauvegarde(
        config, devices, montages.parse_fstab(fstab),
        montages.parse_crypttab(crypttab), True)


def test_voyant_exige_nofail_comme_le_geste():
    cle = "/etc/cryptsetup-keys.d/sauvegardes.key"
    fstab_ok = "UUID=F-1 /mnt/sauvegardes ext4 defaults,nofail 0 2\n"
    ok = _etat(f"sauvegardes UUID=L-1 {cle} luks,nofail\n", fstab_ok)
    assert ok.niveau == "ok"
    sans_nofail = _etat(f"sauvegardes UUID=L-1 {cle} luks\n", fstab_ok)
    assert sans_nofail.geste == montages.GESTE_REPARER_OUVERTURE
    fstab_sans = _etat(f"sauvegardes UUID=L-1 {cle} luks,nofail\n",
                       "UUID=F-1 /mnt/sauvegardes ext4 defaults 0 2\n")
    assert fstab_sans.geste == montages.GESTE_REPARER_OUVERTURE


def test_voyant_ne_promet_pas_une_reparation_refusee():
    """Ligne au même nom visant un AUTRE disque branché : pas de bouton
    « Réparer » (le geste refuserait), l'explication à la place."""
    devices = SYSTEME + [
        _dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
        _dev("sauvegardes", "crypt", "sdb", "ext4", "/mnt/sauvegardes", "F-1"),
        _dev("sdc", fstype="crypto_LUKS", uuid="L-AUTRE")]
    etat = _etat("sauvegardes UUID=L-AUTRE none luks\n", "", devices)
    assert etat.geste == montages.GESTE_AUCUN
    assert "autre disque" in etat.message


def test_diagnostic_reglages_verifie_le_montage():
    from ui.main_window import build_diagnostic_cmd, format_diagnostic, parse_diagnostic
    cmd = build_diagnostic_cmd("/opt/stacks", "/mnt/sauvegardes",
                               "mountpoint -q /mnt/sauvegardes")
    assert "if mountpoint -q /mnt/sauvegardes >/dev/null 2>&1; then echo 'BACKUP|1'" in cmd
    assert "test -d /mnt/sauvegardes" not in cmd
    diag = parse_diagnostic("UNAME|Linux\nDOCKER|Docker version 27\nSTACKS|1\nBACKUP|0\n")
    texte = format_diagnostic(diag, "/opt/stacks", "/mnt/sauvegardes",
                              "Disque de sauvegarde", ("monté", "non monté"))
    assert "Disque de sauvegarde /mnt/sauvegardes : non monté" in texte
