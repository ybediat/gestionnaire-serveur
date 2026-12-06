"""Disque de sauvegarde en clair ou chiffré, et son retour au démarrage.

Révision du 27/09/2026 des briques 10/44/45 (avec Yannis, VM Oracle) : le
conseil clair/chiffré dépend du serveur (système chiffré ?) et du disque
(amovible ?) ; sur un système chiffré, le disque de sauvegarde s'ouvre seul par
un fichier-clé rangé sur le système ; sur un système en clair, un disque interne
en clair se remonte par fstab. Logique pure, sans Qt.
"""
import os
import re

import pytest

from core import montages
from modules.disque import Device, parse_lsblk

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")


def _load(nom):
    with open(os.path.join(FIXTURES, nom), encoding="utf-8") as f:
        return f.read()


def _config(**valeurs):
    base = {"backup_target": "disque_externe", "crypt_mount": "/mnt/sauvegardes",
            "crypt_mapper": "sauvegardes", "backup_target_source": "",
            "backup_target_chiffre": False, "crypt_luks_uuid": "",
            "backup_dir": "/srv/backups"}
    base.update(valeurs)

    class Config:
        def get(self, cle):
            if cle not in base:
                raise KeyError(cle)
            return base[cle]
    return Config()


def _dev(name, dtype="disk", pkname="", fstype="", mountpoint="", uuid="",
         tran="", rm=False):
    return Device(name=name, pkname=pkname, dtype=dtype, size=10**11, rm=rm,
                  hotplug=rm, tran=tran, fstype=fstype, mountpoint=mountpoint,
                  model="", serial="", uuid=uuid)


# Disque en clair monté sur la destination.
CLAIR = [_dev("sda", fstype="", uuid=""), _dev("sda2", "part", "sda", "ext4", "/"),
         _dev("sde", fstype="ext4", mountpoint="/mnt/sauvegardes", uuid="u-e")]
# Disque chiffré (LUKS sur le disque entier), ouvert et monté.
CHIFFRE = [_dev("sda"), _dev("sda2", "part", "sda", "ext4", "/"),
           _dev("sdb", fstype="crypto_LUKS", uuid="L-1"),
           _dev("sauvegardes", "crypt", "sdb", "ext4", "/mnt/sauvegardes", "F-1")]
CONF_CLAIR = dict(backup_target_source="/dev/disk/by-uuid/u-e")
CONF_CHIFFRE = dict(backup_target_chiffre=True,
                    backup_target_source="/dev/mapper/sauvegardes", crypt_luks_uuid="L-1")


# ------------------------------------------------------------------ conseil
def test_recommander_chiffrement():
    assert montages.recommander_chiffrement(True, False)[0] is True
    assert montages.recommander_chiffrement(True, True)[0] is True
    assert montages.recommander_chiffrement(False, True)[0] is True     # USB : il voyage
    chiffrer, raison = montages.recommander_chiffrement(False, False)
    assert chiffrer is False and "ne pourrait pas s'ouvrir seul" in raison
    assert montages.recommander_chiffrement(None, False)[0] is True     # prudence


# ------------------------------------------------------------ disque configuré
def test_disque_sauvegarde_configure():
    devices = parse_lsblk(_load("lsblk_disques.txt"))
    uuid_sdc1 = next(d.uuid for d in devices if d.name == "sdc1")
    assert montages.disque_sauvegarde_configure(_config(crypt_luks_uuid=uuid_sdc1), devices) == "sdc"
    uuid_sdb1 = next(d.uuid for d in devices if d.name == "sdb1")
    conf = _config(backup_target_source=f"/dev/disk/by-uuid/{uuid_sdb1}", crypt_mapper="x",
                   crypt_mount="/nulle/part")
    assert montages.disque_sauvegarde_configure(conf, devices) == "sdb"
    assert montages.disque_sauvegarde_configure(
        _config(crypt_mapper="x", crypt_mount="/nulle/part"), devices) is None
    oracle = parse_lsblk(_load("lsblk_montages.txt"))
    assert montages.disque_sauvegarde_configure(_config(), oracle) == "sdb"   # par le mapper


# ------------------------------------------------------------------ crypttab
def test_crypttab_lecture_et_ajout():
    texte = "# <target> <source> <key> <options>\ndm_crypt-0 UUID=abc none luks,discard\n"
    lignes = montages.parse_crypttab(texte)
    assert [(l.nom, l.cle, l.options) for l in lignes] == [("dm_crypt-0", "none", ("luks", "discard"))]
    cle = montages.chemin_cle("sauvegardes")
    assert cle == "/etc/cryptsetup-keys.d/sauvegardes.key"
    nouveau = montages.ajouter_ligne_crypttab(texte, "sauvegardes", "L-1", cle, "27/09/2026")
    assert nouveau.endswith(f"sauvegardes  UUID=L-1  {cle}  luks,nofail\n")
    assert nouveau.startswith(texte)                          # rien d'autre ne bouge
    assert "ajouté par Gestionnaire Serveur le 27/09/2026" in nouveau
    with pytest.raises(montages.ErreurMontage):               # même nom
        montages.ajouter_ligne_crypttab(nouveau, "sauvegardes", "L-2", cle, "x")
    with pytest.raises(montages.ErreurMontage):               # même UUID
        montages.ajouter_ligne_crypttab(nouveau, "autre", "L-1", cle, "x")
    assert montages.ajouter_ligne_crypttab("", "s", "L-9", cle, "x").startswith("# Disque")
    for mauvais in ("", "a b", "../x", "é"):
        with pytest.raises(montages.ErreurMontage):
            montages.chemin_cle(mauvais)


def test_explication_crypttab_dit_ou_vit_la_cle():
    texte = montages.explication_crypttab("sauvegardes", "L-1", "/etc/cryptsetup-keys.d/s.key")
    assert "système chiffré" in texte and "nofail" in texte


# --------------------------------------------------------- état au démarrage
FSTAB_OK = montages.parse_fstab("UUID=u-e /mnt/sauvegardes ext4 defaults,nofail 0 2\n")
FSTAB_FRAGILE = montages.parse_fstab("/dev/sde /mnt/sauvegardes ext4 defaults 0 2\n")
FSTAB_CHIFFRE = montages.parse_fstab("UUID=F-1 /mnt/sauvegardes ext4 defaults,nofail 0 2\n")
CRYPTTAB_AUTO = montages.parse_crypttab(
    "sauvegardes UUID=L-1 /etc/cryptsetup-keys.d/sauvegardes.key luks,nofail\n")


def _etat(devices, conf, fstab, crypttab, racine):
    return montages.etat_demarrage_sauvegarde(_config(**conf), devices, fstab, crypttab, racine)


def test_etat_disque_en_clair():
    e = _etat(CLAIR, CONF_CLAIR, FSTAB_OK, [], False)
    assert (e.niveau, e.geste) == ("ok", montages.GESTE_AUCUN)
    e = _etat(CLAIR, CONF_CLAIR, [], [], False)
    assert (e.niveau, e.geste) == ("warning", montages.GESTE_RENDRE_AUTOMATIQUE)
    e = _etat(CLAIR, CONF_CLAIR, FSTAB_FRAGILE, [], False)
    assert e.geste == montages.GESTE_CORRIGER_DEMARRAGE and e.ligne.source == "/dev/sde"


def test_etat_disque_chiffre():
    e = _etat(CHIFFRE, CONF_CHIFFRE, FSTAB_CHIFFRE, CRYPTTAB_AUTO, True)
    assert e.niveau == "ok" and "fichier-clé" in e.message
    e = _etat(CHIFFRE, CONF_CHIFFRE, [], [], True)
    assert e.geste == montages.GESTE_OUVRIR_AUTO
    # crypttab sans fichier-clé (« none » = passphrase demandée) : pas automatique.
    sans_cle = montages.parse_crypttab("sauvegardes UUID=L-1 none luks,nofail\n")
    assert _etat(CHIFFRE, CONF_CHIFFRE, FSTAB_CHIFFRE, sans_cle, True).geste == montages.GESTE_OUVRIR_AUTO


def test_chiffre_sur_systeme_en_clair_jamais_de_cle():
    e = _etat(CHIFFRE, CONF_CHIFFRE, [], [], False)
    assert e.geste == montages.GESTE_AUCUN                    # pas d'ouverture auto proposée
    assert "en clair serait plus simple" in e.message         # disque interne
    usb = [d if d.name != "sdb" else _dev("sdb", fstype="crypto_LUKS", uuid="L-1",
                                          tran="usb", rm=True) for d in CHIFFRE]
    assert "en clair serait plus simple" not in _etat(usb, CONF_CHIFFRE, [], [], False).message


def test_etat_sans_savoir_si_le_systeme_est_chiffre():
    e = _etat(CHIFFRE, CONF_CHIFFRE, [], [], None)
    assert e.geste == montages.GESTE_AUCUN and "Aucune ouverture automatique" in e.message
    assert _etat(CHIFFRE, CONF_CHIFFRE, [], None, None).niveau == "info"


def test_etat_sans_destination_ou_disque_absent():
    assert _etat(CLAIR, dict(backup_target="interne"), [], [], False) is None
    absent = [d for d in CLAIR if d.name != "sde"]
    assert _etat(absent, CONF_CLAIR, [], [], False).niveau == "danger"


# ------------------------------------------------------- résumé de destination
def test_resume_destination():
    assert montages.resume_destination(_config(backup_target="interne"), CLAIR, False) \
        == ("Interne (/srv/backups)", "ok")
    absent = [d for d in CLAIR if d.name != "sde"]
    texte, niveau = montages.resume_destination(_config(**CONF_CLAIR), absent, False)
    assert niveau == "danger" and "NON MONTÉ" in texte
    # En clair sur un système en clair, disque interne : c'est le choix conseillé.
    assert montages.resume_destination(_config(**CONF_CLAIR), CLAIR, False)[1] == "ok"
    # En clair alors que le système est chiffré : l'avertissement reste.
    assert montages.resume_destination(_config(**CONF_CLAIR), CLAIR, True)[1] == "warning"
    assert montages.resume_destination(_config(**CONF_CHIFFRE), CHIFFRE, True)[1] == "ok"


# ----------------------------------------------------------------- commandes
def test_commandes_d_ecriture_commencent_par_sudo():
    for cmd in (
        montages.build_fichier_cle_cmd("sauvegardes"),
        montages.build_tester_cle_cmd("/dev/sdb", "/etc/cryptsetup-keys.d/sauvegardes.key"),
        montages.build_ajouter_cle_cmd("/dev/sdb", "/etc/cryptsetup-keys.d/sauvegardes.key"),
        montages.build_preuve_ouverture_auto_cmd("sauvegardes", "/mnt/sauvegardes"),
        montages.build_preparer_clair_cmd("/dev/sdb"),
    ):
        assert cmd.startswith("sudo "), cmd
    for cmd in (montages.build_crypttab_lecture_cmd(), montages.build_uuid_cmd("/dev/sdb")):
        assert not cmd.startswith("sudo")


def test_fichier_cle_jamais_ecrase():
    cmd = montages.build_fichier_cle_cmd("sauvegardes")
    assert "[ -e /etc/cryptsetup-keys.d/sauvegardes.key ] || head -c 64 /dev/urandom" in cmd
    assert "umask 077" in cmd and "chmod 400" in cmd
    with pytest.raises(montages.ErreurMontage):
        montages.build_fichier_cle_cmd("x; rm")


def test_la_passphrase_passe_par_stdin_jamais_en_argument():
    cmd = montages.build_ajouter_cle_cmd("/dev/sdb", "/etc/cryptsetup-keys.d/s.key")
    assert "--key-file=-" in cmd
    assert cmd.endswith("/dev/sdb /etc/cryptsetup-keys.d/s.key")


def test_preuve_rejoue_la_chaine_du_demarrage():
    cmd = montages.build_preuve_ouverture_auto_cmd("sauvegardes", "/mnt/sauvegardes")
    ordre = ["umount /mnt/sauvegardes", "cryptsetup close sauvegardes",
             "systemd-cryptsetup@$(systemd-escape sauvegardes).service", "&& mount /mnt/sauvegardes"]
    positions = [cmd.index(morceau) for morceau in ordre]
    assert positions == sorted(positions)


def test_preparation_en_clair_gardee_cote_serveur():
    cmd = montages.build_preparer_clair_cmd("/dev/sdb")
    assert "lsblk -nro MOUNTPOINT" in cmd
    assert cmd.index("wipefs -a") < cmd.index("mkfs.ext4 -q -L sauvegardes")
    assert not re.search(r"mkfs\S*\s+(?:\S+\s+)*-F\b", cmd)


def _fixture_pour(cmd):
    from core.fake_fixtures import FIXTURES as TABLE

    for motif, spec, code in TABLE:
        if re.search(motif, cmd):
            return spec, code
    return None, 127


def test_chaque_commande_a_sa_reponse_factice():
    for cmd in (
        montages.build_crypttab_lecture_cmd(),
        montages.build_uuid_cmd("/dev/sdb"),
        montages.build_fichier_cle_cmd("sauvegardes"),
        montages.build_ajouter_cle_cmd("/dev/sdb", "/etc/cryptsetup-keys.d/s.key"),
        montages.build_preuve_ouverture_auto_cmd("sauvegardes", "/mnt/sauvegardes"),
        montages.build_preparer_clair_cmd("/dev/sdb"),
    ):
        spec, code = _fixture_pour(cmd)
        assert spec is not None and code == 0, cmd
    assert _fixture_pour(montages.build_tester_cle_cmd("/dev/sdb", "/k"))[1] == 0
    # L'UUID factice ne vient PAS de la fixture lsblk de la brique 10.
    assert _fixture_pour(montages.build_uuid_cmd("/dev/sdb"))[0].strip().count("-") == 4
