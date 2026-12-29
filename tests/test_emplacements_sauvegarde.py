"""« Où vont les copies » : une ligne par emplacement, un seul geste chacune."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from core import emplacements_sauvegarde as es
from core import montages
from modules.disque import Device, _Step, build_tester_passphrase_cmd

GO = 10**9


def _dev(name, pkname="", dtype="disk", **autres):
    champs = dict(size=100 * GO, rm=False, hotplug=False, tran="sata", fstype="",
                  mountpoint="", model="", serial="", uuid="")
    return Device(name=name, pkname=pkname, dtype=dtype, **{**champs, **autres})


SYSTEME = [_dev("sda", model="SSD"), _dev("sda1", "sda", "part", fstype="ext4", mountpoint="/")]
CLAIR = [_dev("sdb", model="Seagate"), _dev("sdb1", "sdb", "part", fstype="ext4", uuid="b-1")]
CHIFFRE = [_dev("sdc", model="WD", tran="usb", fstype="crypto_LUKS", uuid="luks-c")]
OUVERT = [_dev("sauvegardes", "sdc", "crypt", fstype="ext4", mountpoint="/mnt/sauvegardes",
               uuid="c-1")]
VIDE = [_dev("sdd", model="Neuf")]

INTERNE = {
    "backup_target": "interne", "backup_target_chiffre": False, "backup_target_source": "",
    "backup_dir": "/srv/backups", "crypt_mount": "/mnt/sauvegardes",
    "crypt_mapper": "sauvegardes", "crypt_luks_uuid": "", "disques_donnees_chiffres": [],
}
SUR_WD = {**INTERNE, "backup_target": "disque_externe", "backup_target_chiffre": True,
          "backup_target_source": "/dev/mapper/sauvegardes", "crypt_luks_uuid": "luks-c"}


def _lister(config, devices, fstab="", reprise=None, libres=None, racine=False):
    return es.lister(config, devices, "sda", montages.parse_fstab(fstab), [], racine,
                     libres, reprise)


def test_une_seule_ligne_utilisee_et_un_geste_par_ligne():
    lignes = _lister(INTERNE, SYSTEME + CLAIR + CHIFFRE + VIDE)
    assert [e.cle for e in lignes] == [es.DOSSIER, "sdb", "sdc", "sdd"]
    assert [e.utilise for e in lignes] == [True, False, False, False]
    assert [e.geste for e in lignes] == ["", *[es.UTILISER_DISQUE] * 3]
    assert [e.etat for e in lignes[1:]] == [
        "Contient déjà des fichiers.", "Chiffré, verrouillé.", "Vide."]


def test_le_disque_systeme_n_est_jamais_propose():
    assert "sda" not in {e.cle for e in _lister(INTERNE, SYSTEME + VIDE)}


def test_disque_en_service():
    libres = {"/mnt/sauvegardes": montages.Remplissage(100, 40, 60 * 1024**3)}
    lignes = _lister(SUR_WD, SYSTEME + CLAIR + CHIFFRE + OUVERT, libres=libres)
    assert (lignes[0].cle, lignes[0].geste) == ("sdc", es.RETIRER)
    assert "Chiffré, prêt. 60,0 Go libres." in lignes[0].etat
    assert lignes[-1].geste == es.UTILISER_DOSSIER


def test_disque_choisi_mais_ferme_ou_absent():
    ferme = _lister(SUR_WD, SYSTEME + CHIFFRE)[0]
    assert (ferme.cle, ferme.niveau, ferme.geste) == ("sdc", "danger", es.REMETTRE)
    absent = _lister(SUR_WD, SYSTEME + VIDE)[0]
    assert (absent.cle, absent.niveau, absent.geste) == (es.ABSENT, "danger", "")


@pytest.mark.parametrize("devices, fstab, extrait", [
    ([CLAIR[0], replace(CLAIR[1], mountpoint="/mnt/films")], "", "/mnt/films"),
    (CLAIR, "UUID=b-1 /mnt/films ext4 defaults,nofail 0 2\n", "pas monté"),
    ([CLAIR[0], _dev("vg-x", "sdb", "lvm", fstype="ext4")], "", "ensemble"),
])
def test_disque_pris_par_des_donnees_sans_bouton(devices, fstab, extrait):
    ligne = _lister(INTERNE, SYSTEME + devices, fstab)[-1]
    assert ligne.pris and not ligne.geste and extrait in ligne.etat


def test_disque_de_donnees_chiffre_reserve():
    config = {**INTERNE, "disques_donnees_chiffres": ["luks-c"]}
    ligne = _lister(config, SYSTEME + CHIFFRE)[-1]
    assert ligne.pris and not ligne.geste


def test_disque_monte_sous_d_autres_noms_reste_utilisable():
    monte = [CLAIR[0], replace(CLAIR[1], mountpoint="/mnt/backup")]
    ligne = _lister(INTERNE, SYSTEME + monte, reprise=lambda nom: nom == "sdb")[-1]
    assert ligne.geste == es.UTILISER_DISQUE


def test_dossier_place_sur_un_autre_disque_dit_lequel():
    monte = [CLAIR[0], replace(CLAIR[1], mountpoint="/srv/backups")]
    assert _lister(INTERNE, SYSTEME + monte)[0].titre == "Seagate"
    assert _lister(INTERNE, SYSTEME)[0].titre == "Disque du système"


def test_deux_disques_du_meme_modele_sont_departages():
    lignes = _lister(INTERNE, SYSTEME + VIDE + [replace(VIDE[0], name="sde")])
    assert [e.precision[-5:] for e in lignes[1:]] == ["(sdd)", "(sde)"]


def test_garder_est_coche_d_avance_et_effacer_jamais_conseille_a_cote():
    for disque in (CLAIR, CHIFFRE):
        choix, defaut = es.choix_contenu(SYSTEME + disque, disque[0], "", True)
        assert [c.cle for c in choix] == [es.GARDER, es.CHIFFRER, es.CLAIR]
        assert defaut == es.GARDER
        assert not any("conseillé" in c.titre for c in choix)


@pytest.mark.parametrize("racine, attendu", [(True, es.CHIFFRER), (False, es.CLAIR)])
def test_disque_vide_choix_conseille(racine, attendu):
    choix, defaut = es.choix_contenu(SYSTEME + VIDE, VIDE[0], "", racine)
    assert defaut == attendu and es.GARDER not in {c.cle for c in choix}


def test_effacement_refuse_reste_montre_mais_grise():
    choix, defaut = es.choix_contenu(SYSTEME + VIDE, VIDE[0], "Refus : déclaré.", True)
    assert defaut == "" and all(c.refus for c in choix)
    choix, defaut = es.choix_contenu(SYSTEME + CLAIR, CLAIR[0], "Refus : déclaré.", True)
    assert defaut == es.GARDER and not choix[0].refus


def test_ligne_de_demarrage_d_un_ancien_disque_signalee():
    """Même dossier, autre disque : l'ancien reviendrait au démarrage, pas lui."""
    config = {**SUR_WD, "backup_target_chiffre": False, "crypt_luks_uuid": "",
              "backup_target_source": "/dev/disk/by-uuid/b-1"}
    devices = SYSTEME + [CLAIR[0], replace(CLAIR[1], mountpoint="/mnt/sauvegardes")]
    ligne = "UUID={} /mnt/sauvegardes ext4 defaults,nofail 0 2\n"
    ancien = montages.etat_demarrage_sauvegarde(
        config, devices, montages.parse_fstab(ligne.format("autre")), [], False)
    assert (ancien.niveau, ancien.geste) == ("warning", montages.GESTE_RENDRE_AUTOMATIQUE)
    juste = montages.etat_demarrage_sauvegarde(
        config, devices, montages.parse_fstab(ligne.format("b-1")), [], False)
    assert juste.niveau == "ok"


class _Page:
    """Ce qu'il faut de la page pour les étapes qui libèrent l'emplacement."""

    def __init__(self, config):
        self._config = config


@pytest.fixture
def erreurs(monkeypatch):
    from modules import disque

    vues = []
    monkeypatch.setattr(disque, "show_error", lambda *a: vues.append(a[1]))
    return vues


def test_changer_de_disque_libere_d_abord_l_ancien(erreurs):
    from modules.disque import DisquePage

    devices = SYSTEME + CLAIR + CHIFFRE + OUVERT
    etapes = DisquePage._etapes_liberer(_Page(SUR_WD), "sdb", devices)
    assert [type(e) for e in etapes] == [_Step, _Step]
    assert "umount /mnt/sauvegardes" in etapes[0].cmd and "luksClose" in etapes[1].cmd
    # Le disque visé est déjà en place, ou l'emplacement est libre : rien à faire.
    assert DisquePage._etapes_liberer(_Page(SUR_WD), "sdc", devices) == []
    assert DisquePage._etapes_liberer(_Page(SUR_WD), "sdb", SYSTEME + CLAIR + CHIFFRE) == []
    assert not erreurs


def test_un_disque_inconnu_n_est_jamais_demonte(erreurs):
    from modules.disque import DisquePage

    occupe = SYSTEME + VIDE + [CLAIR[0], replace(CLAIR[1], mountpoint="/mnt/sauvegardes")]
    assert DisquePage._etapes_liberer(_Page(SUR_WD), "sdd", occupe + CHIFFRE) is None
    assert len(erreurs) == 1


def test_verification_du_mot_de_passe_n_ouvre_rien_et_ne_le_montre_pas():
    cmd = build_tester_passphrase_cmd("/dev/sdc")
    assert "--test-passphrase" in cmd and "--key-file=-" in cmd
