"""Tests de la brique 77 (Disques et montages) — logique pure, sans Qt.

Les fixtures du mode `--fake` (`lsblk_montages.txt`, `fstab_donnees.txt`,
`df_montages.txt`…) sont consommées ici : un disque Oracle typique, dont la
ligne fstab du disque de données a été écrite « à la main » (`/dev/sdc`, sans
`nofail`) — exactement le cas que la brique doit savoir reconnaître et corriger.
"""
import os
import re
from types import SimpleNamespace

import pytest

from core import montages
from core.edition_fichier import (
    analyser_lecture,
    build_ecriture_cmd,
    empreinte,
    validateur_pour,
)
from modules.disque import parse_findmnt_source, parse_lsblk, system_disk_name

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")
UUID_DONNEES = "3f2a6b9e-1c4d-4e7f-a8b2-5d6e7f8a9b0c"


def _load(nom: str) -> str:
    with open(os.path.join(FIXTURES, nom), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def etat():
    sortie = _load("lsblk_montages.txt")
    devices = parse_lsblk(sortie)
    extras = montages.parse_lsblk_extras(sortie)
    systeme = system_disk_name(devices, parse_findmnt_source(_load("findmnt_root.txt")))
    fstab_texte = _load("fstab_donnees.txt")
    return SimpleNamespace(
        devices=devices, extras=extras, systeme=systeme,
        fstab_texte=fstab_texte, fstab=montages.parse_fstab(fstab_texte),
    )


def _config(**valeurs):
    class Config:
        def get(self, cle):
            if cle not in valeurs:
                raise KeyError(cle)
            return valeurs[cle]
    return Config()


def _device(etat, nom):
    return next(d for d in etat.devices if d.name == nom)


# ------------------------------------------------------------------ lectures
def test_lsblk_derive_de_la_brique_10_avec_label_et_pttype():
    from modules.disque import build_lsblk_cmd as lsblk_10

    assert montages.build_lsblk_cmd() == lsblk_10() + ",LABEL,PTTYPE"


def test_extras_lsblk(etat):
    assert etat.extras["sda"]["pttype"] == "gpt"
    assert etat.extras["sda2"]["label"] == "cloudimg-rootfs"
    assert etat.extras["sdd"] == {"label": "", "pttype": ""}


def test_parse_df_et_racine_docker():
    df = montages.parse_df(_load("df_montages.txt"))
    assert set(df) == {"/", "/boot/efi", "/mnt/sauvegardes", "/mnt/donnees"}
    assert df["/mnt/donnees"].utilise == 42949672960
    assert df["/mnt/donnees"].pourcentage == 41
    assert montages.parse_docker_root(_load("docker_root_dir.txt")) == "/var/lib/docker"
    assert montages.parse_docker_root("") == ""


def test_lectures_sans_sudo():
    for cmd in (montages.build_lsblk_cmd(), montages.build_fstab_lecture_cmd(),
                montages.build_df_cmd(), montages.build_docker_root_cmd()):
        assert not cmd.startswith("sudo")


# --------------------------------------------------------------------- fstab
def test_parse_fstab_commentaires_tabulations_et_echappements():
    texte = (
        "# commentaire\n"
        "\n"
        "LABEL=racine\t/\text4\terrors=remount-ro\t0 1\n"
        "   UUID=abc /mnt/mes\\040donnees ext4 defaults,nofail 0 2\n"
        "/dev/sdb1 /mnt/x ext4\n"
        "PARTUUID=12-34 /boot vfat umask=0077 0 1\n"
    )
    lignes = montages.parse_fstab(texte)
    assert [l.index for l in lignes] == [2, 3, 4, 5]
    assert lignes[0].source == "LABEL=racine" and lignes[0].options == ("errors=remount-ro",)
    assert lignes[1].point == "/mnt/mes donnees"
    assert lignes[1].a_nofail
    assert lignes[2].options == ("defaults",)   # options absentes = defaults
    assert lignes[3].source.startswith("PARTUUID=")


def test_designation_fragile():
    for source in ("/dev/sdc", "/dev/sdb1", "/dev/vdb", "/dev/xvdf", "/dev/nvme1n1p2"):
        assert montages.designation_fragile(source), source
    for source in ("UUID=abc", "LABEL=x", "/dev/disk/by-uuid/abc",
                   "/dev/oracleoci/oraclevdb", "/dev/mapper/donnees"):
        assert not montages.designation_fragile(source), source


# ---------------------------------------------------------------------- rôles
def test_roles_du_disque_oracle(etat):
    sauvegarde = montages.disques_sauvegarde(_config(), etat.devices)
    roles = {
        d.name: montages.role_disque(etat.devices, etat.extras, d.name,
                                     etat.systeme, sauvegarde)
        for d in montages.disques(etat.devices)
    }
    assert roles == {
        "sda": montages.ROLE_SYSTEME,
        "sdb": montages.ROLE_SAUVEGARDE,     # LUKS : géré par la page Sauvegardes
        "sdc": montages.ROLE_DONNEES,
        "sdd": montages.ROLE_VIERGE,
    }


def test_disque_sauvegarde_reconnu_par_la_configuration(etat):
    # Un disque CLAIR désigné comme destination reste celui de la page Sauvegardes.
    config = _config(backup_target="disque_externe", crypt_mount="/mnt/donnees",
                     backup_target_source="")
    assert "sdc" in montages.disques_sauvegarde(config, etat.devices)


def test_table_de_partitions_sans_partition_n_est_pas_vierge(etat):
    extras = dict(etat.extras, sdd={"label": "", "pttype": "gpt"})
    assert not montages.est_vierge(etat.devices, extras, "sdd")
    assert montages.est_vierge(etat.devices, etat.extras, "sdd")


def test_volumes_du_disque(etat):
    assert [v.name for v in montages.volumes_du_disque(etat.devices, "sdc")] == ["sdc"]
    assert [v.name for v in montages.volumes_du_disque(etat.devices, "sda")] == ["sda1", "sda2"]
    assert montages.volumes_du_disque(etat.devices, "sdd") == []


# -------------------------------------------------------------------- verdicts
def test_verdict_ligne_faite_a_la_main(etat):
    sdc = _device(etat, "sdc")
    verdict = montages.analyser_volume(sdc, etat.fstab, "donnees", sdc.tran)
    assert verdict.etat == montages.ETAT_A_CORRIGER
    assert verdict.ligne.source == "/dev/sdc"
    assert len(verdict.problemes) == 3          # nom fragile, sans nofail, iSCSI sans _netdev
    assert montages.MSG_SANS_NOFAIL in verdict.problemes
    assert montages.MSG_SANS_NETDEV in verdict.problemes
    assert verdict.gestes[0] == montages.GESTE_CORRIGER


def _volume(**champs):
    base = dict(name="sde", pkname="", dtype="disk", size=1, rm=False, hotplug=False,
                tran="", fstype="ext4", mountpoint="", model="", serial="",
                uuid="aaaa-bbbb")
    base.update(champs)
    from modules.disque import Device
    return Device(**base)


def test_les_six_verdicts():
    ok = montages.parse_fstab("UUID=aaaa-bbbb /mnt/d ext4 defaults,nofail 0 2\n")
    v = montages.analyser_volume(_volume(mountpoint="/mnt/d"), ok)
    assert (v.etat, v.niveau) == (montages.ETAT_OK, "ok")
    assert montages.GESTE_DESACTIVER in v.gestes

    v = montages.analyser_volume(_volume(mountpoint="/mnt/d"), [])
    assert v.etat == montages.ETAT_TEMPORAIRE
    assert v.gestes[0] == montages.GESTE_PERMANENT

    v = montages.analyser_volume(_volume(), ok)
    assert v.etat == montages.ETAT_ABSENT
    assert v.gestes[0] == montages.GESTE_MONTER_FSTAB

    fragile = montages.parse_fstab("/dev/sde /mnt/d ext4 defaults,nofail 0 2\n")
    v = montages.analyser_volume(_volume(mountpoint="/mnt/d"), fragile)
    assert v.etat == montages.ETAT_A_CORRIGER and len(v.problemes) == 1

    v = montages.analyser_volume(_volume(), [])
    assert (v.etat, v.gestes) == (montages.ETAT_INUTILISE, (montages.GESTE_MONTER,))

    v = montages.analyser_volume(_volume(fstype="ntfs", mountpoint="/mnt/w"), [])
    assert v.etat == montages.ETAT_NON_GERE and v.gestes == (montages.GESTE_EXPLORER,)


def test_monte_ailleurs_que_declare_sans_proposer_corriger():
    ok = montages.parse_fstab("UUID=aaaa-bbbb /mnt/d ext4 defaults,nofail 0 2\n")
    v = montages.analyser_volume(_volume(mountpoint="/mnt/autre"), ok)
    assert v.etat == montages.ETAT_A_CORRIGER
    assert montages.GESTE_CORRIGER not in v.gestes


def test_correspondance_par_label_et_par_point(etat):
    sda2 = _device(etat, "sda2")
    ligne = etat.fstab[0]                       # LABEL=cloudimg-rootfs /
    assert montages.correspond(ligne, sda2, "cloudimg-rootfs")
    oracle = montages.parse_fstab("/dev/oracleoci/oraclevdb /mnt/d ext4 defaults 0 2\n")[0]
    assert montages.correspond(oracle, _volume(mountpoint="/mnt/d"))
    assert not montages.correspond(oracle, _volume())


def test_lignes_orphelines(etat):
    orphelines = montages.lignes_orphelines(etat.fstab, etat.devices, etat.extras)
    assert [l.point for l in orphelines] == ["/mnt/archives"]
    # Swap, tmpfs et montages liés ne sont jamais orphelins.
    texte = ("/swapfile none swap sw 0 0\ntmpfs /tmp tmpfs defaults 0 0\n"
             "/srv/a /mnt/b none bind 0 0\n")
    assert montages.lignes_orphelines(montages.parse_fstab(texte), etat.devices, {}) == []


# ------------------------------------------------------------- transformations
def test_corriger_la_ligne_faite_a_la_main(etat):
    sdc = _device(etat, "sdc")
    ligne = montages.analyser_volume(sdc, etat.fstab, "donnees", "iscsi").ligne
    nouveau = montages.corriger_ligne(etat.fstab_texte, ligne, UUID_DONNEES,
                                      "27/09/2026", "iscsi")
    assert (f"UUID={UUID_DONNEES} /mnt/donnees ext4 defaults,nofail,_netdev 0 2"
            in nouveau.splitlines())
    assert "# Corrigé par Gestionnaire Serveur le 27/09/2026 — avant : /dev/sdc" in nouveau
    # Les autres lignes n'ont pas bougé.
    assert nouveau.count("LABEL=cloudimg-rootfs\t/\t ext4") == 1
    verdict = montages.analyser_volume(sdc, montages.parse_fstab(nouveau), "donnees", "iscsi")
    assert verdict.etat == montages.ETAT_OK
    # La ligne lue avant ne correspond plus au fichier : refus.
    with pytest.raises(montages.ErreurMontage):
        montages.corriger_ligne(nouveau, ligne, UUID_DONNEES, "27/09/2026", "iscsi")


def test_corriger_preserve_separateurs_et_options():
    texte = "  /dev/sdb1\t/mnt/x\text4\tnoatime,errors=remount-ro\t0\t2\n"
    ligne = montages.parse_fstab(texte)[0]
    nouveau = montages.corriger_ligne(texte, ligne, "u-1", "01/01/2026")
    assert nouveau.splitlines()[1] == "  UUID=u-1\t/mnt/x\text4\tnoatime,errors=remount-ro,nofail\t0\t2"


def test_corriger_ligne_a_trois_champs():
    texte = "/dev/sdb1 /mnt/x ext4\n"
    ligne = montages.parse_fstab(texte)[0]
    nouveau = montages.corriger_ligne(texte, ligne, "u-1", "01/01/2026")
    assert montages.parse_fstab(nouveau)[0].options == ("defaults", "nofail")


def test_corriger_une_ligne_saine_est_refuse():
    texte = "UUID=u-1 /mnt/x ext4 defaults,nofail 0 2\n"
    with pytest.raises(montages.ErreurMontage):
        montages.corriger_ligne(texte, montages.parse_fstab(texte)[0], "u-1", "01/01/2026")


def test_ajouter_ligne():
    texte = "LABEL=r / ext4 defaults 0 1"          # sans saut de ligne final
    nouveau = montages.ajouter_ligne(texte, "u-1", "/mnt/d", "ext4",
                                     montages.options_montage("iscsi"), "27/09/2026")
    assert nouveau.endswith("UUID=u-1  /mnt/d  ext4  defaults,nofail,_netdev  0  2\n")
    assert "# Disque de données — ajouté par Gestionnaire Serveur le 27/09/2026" in nouveau
    assert nouveau.startswith("LABEL=r / ext4 defaults 0 1\n")
    lignes = montages.parse_fstab(nouveau)
    assert lignes[-1].a_nofail and lignes[-1].a_netdev
    with pytest.raises(montages.ErreurMontage):          # même UUID
        montages.ajouter_ligne(nouveau, "u-1", "/mnt/e", "ext4", "defaults,nofail", "x")
    with pytest.raises(montages.ErreurMontage):          # même point
        montages.ajouter_ligne(nouveau, "u-2", "/mnt/d", "ext4", "defaults,nofail", "x")
    with pytest.raises(montages.ErreurMontage):          # pas d'UUID
        montages.ajouter_ligne(texte, "", "/mnt/d", "ext4", "defaults,nofail", "x")


def test_options_montage():
    assert montages.options_montage() == "defaults,nofail"
    assert montages.options_montage("iscsi") == "defaults,nofail,_netdev"


def test_desactiver_est_reversible(etat):
    ligne = next(l for l in etat.fstab if l.point == "/mnt/archives")
    nouveau = montages.desactiver_ligne(etat.fstab_texte, ligne, "27/09/2026")
    assert "/mnt/archives" not in [l.point for l in montages.parse_fstab(nouveau)]
    ligne_commentee = nouveau.splitlines()[ligne.index]
    prefixe = "# [désactivé le 27/09/2026 par Gestionnaire Serveur] "
    assert ligne_commentee.startswith(prefixe)
    assert ligne_commentee[len(prefixe):] == ligne.brute
    assert len(nouveau.splitlines()) == len(etat.fstab_texte.splitlines())


def test_explication_nomme_chaque_champ():
    texte = montages.explication_ligne("u-1", "/mnt/d", "ext4", "defaults,nofail,_netdev")
    for mot in ("UUID=u-1", "nofail", "_netdev", "0 2"):
        assert mot in texte


# ----------------------------------------------------------- point de montage
def test_valider_point_montage():
    assert montages.valider_point_montage("/mnt/donnees/") == "/mnt/donnees"
    assert montages.valider_point_montage("/srv/data") == "/srv/data"
    for mauvais in ("mnt/x", "/", "/mnt", "/var/lib/x", "/home/u", "/etc/x",
                    "/mnt/a b", "/mnt/é", "/mnt/../etc", "/boot/x"):
        with pytest.raises(montages.ErreurMontage):
            montages.valider_point_montage(mauvais)


def test_point_ne_recouvre_ni_stacks_ni_docker():
    with pytest.raises(montages.ErreurMontage):
        montages.valider_point_montage("/srv/stacks", ["/srv/stacks"])
    with pytest.raises(montages.ErreurMontage):
        montages.valider_point_montage("/srv/stacks/app", ["/srv/stacks"])
    with pytest.raises(montages.ErreurMontage):     # englober la racine Docker
        montages.valider_point_montage("/mnt/data", ["/mnt/data/docker"])
    assert montages.valider_point_montage("/srv/stacks2", ["/srv/stacks"]) == "/srv/stacks2"


def test_point_deja_pris(etat):
    assert "sdc" in montages.point_deja_pris("/mnt/donnees", etat.devices, etat.fstab)
    assert "ligne 5" in montages.point_deja_pris("/mnt/archives", etat.devices, etat.fstab)
    assert montages.point_deja_pris("/mnt/neuf", etat.devices, etat.fstab) == ""


# ---------------------------------------------------------- qui utilise le disque
def test_sous_respecte_la_frontiere_de_dossier():
    assert montages.sous("/mnt/donnees", "/mnt/donnees")
    assert montages.sous("/mnt/donnees", "/mnt/donnees/nextcloud")
    assert not montages.sous("/mnt/donnees", "/mnt/donnees2/x")
    assert not montages.sous("/mnt/donnees", "")


def test_utilisateurs_du_montage():
    binds = [
        SimpleNamespace(container="nextcloud", source="/mnt/donnees/nc", destination="/var/www/html/data"),
        SimpleNamespace(container="sftpgo", source="/mnt/donnees/sftp", destination="/srv/sftpgo"),
        SimpleNamespace(container="autre", source="/mnt/donnees2/x", destination="/x"),
    ]
    conteneurs = [SimpleNamespace(name="nextcloud", running=True),
                  SimpleNamespace(name="sftpgo", running=False)]
    volumes = [SimpleNamespace(name="vol", mountpoint="/mnt/donnees/docker/volumes/vol/_data")]
    u = montages.utilisateurs_du_montage(
        "/mnt/donnees", binds, volumes, conteneurs,
        docker_root="/var/lib/docker", destination="/mnt/donnees/sauvegardes",
    )
    noms = [x.nom for x in u]
    assert noms == ["nextcloud", "sftpgo", "volume vol", "Sauvegardes"]
    assert montages.bloquants_demontage(u) == ["nextcloud"]
    assert "Utilisé par : nextcloud" in montages.resume_utilisateurs(u)
    docker = montages.utilisateurs_du_montage("/mnt/donnees", docker_root="/mnt/donnees/docker")
    assert montages.bloquants_demontage(docker) == ["Docker"]
    assert montages.resume_utilisateurs([]).startswith("Rien")


# ---------------------------------------------------------------- disque vierge
def test_garde_disque_vierge(etat):
    sauvegarde = montages.disques_sauvegarde(_config(), etat.devices)
    g = lambda nom: montages.garde_disque_vierge(
        etat.devices, etat.extras, nom, etat.systeme, sauvegarde)
    assert g("sdd") is None
    assert "système" in g("sda")
    assert "sauvegarde" in g("sdb")
    assert "monté" in g("sdc")
    assert "invalide" in g("sda1")


def test_commande_de_formatage_rejoue_la_garde_cote_serveur():
    cmd = montages.build_mkfs_vierge_cmd("/dev/sdd", "donnees")
    assert cmd.startswith("sudo sh -c ")
    assert "blkid -p" in cmd and "lsblk -nro NAME" in cmd and "findmnt" in cmd
    assert "mkfs.ext4 -q -L donnees" in cmd
    assert not re.search(r"mkfs\S*\s+(?:\S+\s+)*-F\b", cmd)
    assert "wipefs" not in cmd and "dd " not in cmd
    for mauvaise in ("", "trop-longue-etiquette", "a b", "é"):
        with pytest.raises(montages.ErreurMontage):
            montages.build_mkfs_vierge_cmd("/dev/sdd", mauvaise)


def test_toute_ecriture_commence_par_sudo():
    ecritures = [
        montages.build_mkfs_vierge_cmd("/dev/sdd", "donnees"),
        montages.build_mkdir_point_cmd("/mnt/d"),
        montages.build_mount_volume_cmd("/dev/sdc", "/mnt/d"),
        montages.build_mount_fstab_cmd("/mnt/d"),
        montages.build_remonter_par_fstab_cmd("/mnt/d"),
        montages.build_mount_fake_cmd(),
        montages.build_daemon_reload_cmd(),
        montages.build_chown_point_cmd("/mnt/d", "yannis"),
        montages.build_umount_cmd("/dev/sdc", "/mnt/d"),
    ]
    for cmd in ecritures:
        assert cmd.startswith("sudo "), cmd
    # La vérification du point, elle, est une lecture.
    assert montages.build_point_libre_cmd("/mnt/d").startswith("sh -c ")


# ------------------------------------------------------------- validateur fstab
def test_validateur_fstab_dans_l_editeur():
    validateur = validateur_pour("/etc/fstab")
    assert validateur is not None and validateur.identifiant == "fstab"
    cmd = build_ecriture_cmd("/etc/fstab", "x\n", "20260927-120000", sha_attendu="a",
                             sudo=True, validateur="fstab")
    # Le fichier CANDIDAT est vérifié avant de remplacer l'original.
    assert cmd.index('findmnt --verify --tab-file "$T"') < cmd.index('mv "$T" "$F"')


def test_fixture_de_lecture_fstab_coherente():
    lecture = analyser_lecture(_load("edition_lecture_fstab.txt"))
    assert lecture.etat == "ok"
    assert lecture.contenu == _load("fstab_donnees.txt")
    assert lecture.sha == empreinte(lecture.contenu)
    assert lecture.validateur == "fstab"


# ---------------------------------------------------------------- mode fake
def _fixture_pour(cmd):
    from core.fake_fixtures import FIXTURES as TABLE

    for motif, spec, code in TABLE:
        if re.search(motif, cmd):
            return spec, code
    return None, 127


def test_chaque_commande_a_sa_reponse_factice():
    from core.edition_fichier import build_lecture_cmd

    attendus = {
        montages.build_lsblk_cmd(): "fichier:lsblk_montages.txt",
        montages.build_fstab_lecture_cmd(): "fichier:fstab_donnees.txt",
        montages.build_df_cmd(): "fichier:df_montages.txt",
        montages.build_docker_root_cmd(): "fichier:docker_root_dir.txt",
        build_lecture_cmd("/etc/fstab"): "fichier:edition_lecture_fstab.txt",
    }
    for cmd, spec in attendus.items():
        assert _fixture_pour(cmd) == (spec, 0), cmd
    ecriture = build_ecriture_cmd("/etc/fstab", "x\n", "20260927-120000",
                                  sha_attendu="a", sudo=True, validateur="fstab")
    for cmd in (
        ecriture,
        montages.build_mkfs_vierge_cmd("/dev/sdd", "donnees"),
        montages.build_mkdir_point_cmd("/mnt/d"),
        montages.build_point_libre_cmd("/mnt/d"),
        montages.build_mount_volume_cmd("/dev/sdd", "/mnt/d"),
        montages.build_mount_fstab_cmd("/mnt/d"),
        montages.build_remonter_par_fstab_cmd("/mnt/d"),
        montages.build_mount_fake_cmd(),
        montages.build_daemon_reload_cmd(),
        montages.build_chown_point_cmd("/mnt/d", "yannis"),
        montages.build_umount_cmd("/dev/sdc", "/mnt/d"),
    ):
        spec, code = _fixture_pour(cmd)
        assert spec is not None and code == 0, cmd
    # Le lsblk de la brique 10 garde SA fixture.
    from modules.disque import build_lsblk_cmd as lsblk_10
    assert _fixture_pour(lsblk_10()) == ("fichier:lsblk_disques.txt", 0)
