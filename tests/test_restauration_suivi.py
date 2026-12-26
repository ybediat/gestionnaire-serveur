"""Relecture bêta du 21/12/2026 (restauration) : écriture suivie côté
serveur, tuyaux fiables, lecture des paquets par la reconstruction, marques
qui font sauter la sauvegarde de nuit.

Les tests qui EXÉCUTENT un script shell sont sautés sans `sh` (Windows)."""
import os
import shutil
import subprocess
from datetime import datetime

import pytest

from core import restauration_suivi as rs
from core.recharge_bases import build_restore_maria_reel_cmd, tuyau_fiable
from modules.backups import BackupEntry
from modules.restauration import (
    build_demarrer_stack_cmd,
    build_place_extraction_cmd,
    chemins_dans_volumes,
    entrees_reconstruction,
    lire_listings_paquets,
    paquets_recents,
)

SH = shutil.which("sh")
LINUX = SH is not None and shutil.which("setsid") is not None and shutil.which("tail") is not None
avec_sh = pytest.mark.skipif(not LINUX, reason="sh/setsid/tail absents (Windows)")

ID = "20261221-203000-abcdef"


def _lancer(commande, home, env_sup=None):
    env = dict(os.environ, HOME=str(home))
    env.update(env_sup or {})
    return subprocess.run([SH, "-c", commande], env=env, capture_output=True, text=True,
                          timeout=30)


# ------------------------------------------------------------ marques (G1)
def test_identifiant_refuse_un_suffixe_bizarre():
    assert rs.nouvel_identifiant(datetime(2026, 12, 21, 20, 30), "abcdef") == ID
    with pytest.raises(ValueError):
        rs.nouvel_identifiant(aleatoire="../../x")


def test_effacer_noms_exacts_seulement():
    cmd = rs.build_effacer_cmd(ID, ["nextcloud", "nextcloud-db"])
    assert cmd.startswith("rm -f -- ")
    assert "*" not in cmd and "-r" not in cmd.split()
    with pytest.raises(ValueError):
        rs.build_effacer_cmd("../x", [])
    with pytest.raises(ValueError):
        rs.build_effacer_cmd(ID, ["a;rm"])


@avec_sh
def test_ecriture_reussie_marque_ecrite(tmp_path):
    suivi = rs.Suivi("Nextcloud", ("nextcloud",), ("nextcloud",), "nextcloud", "/s/x.tar.gz", ID)
    r = _lancer(rs.envelopper_ecriture("echo bonjour", suivi), tmp_path)
    assert r.returncode == 0
    assert "bonjour" in r.stdout
    marque = tmp_path / rs.DOSSIER_MARQUES / (rs.PREFIXE_MARQUE + ID)
    assert "etat=ecrite" in marque.read_text()
    assert (tmp_path / rs.DOSSIER_CONTENEURS / "nextcloud").exists()
    # Relue par la page, puis effacée : plus rien.
    lu = rs.lire_marques(_lancer(rs.build_lire_cmd(), tmp_path).stdout)
    assert [m.etat for m in lu] == ["ecrite"]
    assert lu[0].relancer == ("nextcloud",) and not lu[0].vivante
    assert _lancer(rs.build_effacer_cmd(ID, ["nextcloud"]), tmp_path).returncode == 0
    assert not marque.exists()
    assert not (tmp_path / rs.DOSSIER_CONTENEURS / "nextcloud").exists()


@avec_sh
def test_ecriture_ratee_rend_son_code_et_le_note(tmp_path):
    suivi = rs.Suivi("App", ("app",), (), "", "", ID)
    r = _lancer(rs.envelopper_ecriture("exit 3", suivi), tmp_path)
    assert r.returncode == 3
    marque = tmp_path / rs.DOSSIER_MARQUES / (rs.PREFIXE_MARQUE + ID)
    assert "etat=echec 3" in marque.read_text()


def test_message_marque_date_jj_mm_aaaa():
    epoch = int(datetime(2026, 12, 21, 20, 30).timestamp())
    sortie = (f"@@@MARQUE {ID}\netat=echec 1\ndate={epoch}\nlibelle=Nextcloud\n"
              "conteneurs=nextcloud\nrelancer=nextcloud\nmaintenance=\nsecurite=\n")
    (marque,) = rs.lire_marques(sortie)
    texte = rs.message_marque(marque)
    assert "21/12/2026 à 20:30" in texte
    assert "moitié" in texte and "nextcloud" in texte


def test_marque_illisible_ignoree():
    assert rs.lire_marques("@@@MARQUE pas-un-id\netat=ecrite\n") == []
    assert rs.lire_marques(f"@@@MARQUE {ID}\nconteneurs=a;b\n") == []


# ------------------------------------------------------- tuyau fiable (M5)
@avec_sh
def test_tuyau_fiable_voit_l_echec_du_producteur(tmp_path):
    assert _lancer(tuyau_fiable("echo a", "cat >/dev/null"), tmp_path).returncode == 0
    assert _lancer(tuyau_fiable("false", "cat >/dev/null"), tmp_path).returncode == 1
    assert _lancer(tuyau_fiable("echo a", "exit 4"), tmp_path).returncode == 4


# --------------------------------------------------------- MariaDB (M1)
def test_maria_supprime_les_bases_que_le_dump_recree():
    cmd = build_restore_maria_reel_cmd("/srv/b/maria_x.sql.gz", "wp-db", "root", "MARIADB_ROOT_PASSWORD")
    assert "DROP DATABASE IF EXISTS" in cmd
    assert "gunzip -c /srv/b/maria_x.sql.gz" in cmd
    for systeme in ("mysql", "sys", "information_schema", "performance_schema"):
        assert systeme in cmd     # exclues de la suppression


# -------------------------------------------------- restauration à froid (M2)
def test_chemins_dans_volumes():
    sortie = "/var/www/html|true\n/etc/localtime|false\n"
    assert chemins_dans_volumes(sortie, "/var/www/html", ["config", "data"])
    assert not chemins_dans_volumes("/var/www/html|false\n", "/var/www/html", ["data"])
    assert not chemins_dans_volumes("/var/www/html/data|true\n", "/var/www/html", ["config"])
    assert not chemins_dans_volumes("", "/var/www/html", ["data"])


# ------------------------------------------------ reconstruction (G2, M4)
def _e(cat, nom, mtime):
    return BackupEntry(cat, nom, f"/mnt/sauvegardes/{cat}/{nom}", mtime, 1)


def test_reconstruction_lit_le_paquet_le_plus_recent():
    entries = [
        _e("wp", "wp_20261219-020000.gsbackup", 100),
        _e("wp", "wp_20261220-020000.gsbackup", 200),
        _e("wp", "wp_20261221-020000.tar.gz", 300),     # morceau d'une nuit ratée
        _e("vieux", "vieux_20250101-020000.tar.gz", 50),
    ]
    recents = paquets_recents(entries)
    assert [p.filename for p in recents] == ["wp_20261220-020000.gsbackup"]
    paquet = recents[0].path
    listings = lire_listings_paquets(
        f"@@@PAQUET {paquet}\nwp_20261220-020000.tar.gz\nwp_20261220-020000.sql.gz\n"
        "wp_20261220-020000.sha256\nwp_20261220-020000.backup.json\n")
    vus = entrees_reconstruction(entries, listings)
    chemins = sorted(e.path for e in vus)
    assert chemins == sorted([
        "/mnt/sauvegardes/vieux/vieux_20250101-020000.tar.gz",
        paquet + "/wp_20261220-020000.tar.gz",
        paquet + "/wp_20261220-020000.sql.gz",
    ])


def test_reconstruction_ignore_un_paquet_partiel_plus_recent():
    # Contre-relecture du lot 1 : une base sauvegardée à la main avant une mise
    # à jour ne remplace pas le paquet complet de la nuit.
    entries = [
        _e("wp", "wp_20261220-020000.gsbackup", 200),
        _e("wp", "wp_20261221-090000.partiel.gsbackup", 300),
    ]
    assert [p.filename for p in paquets_recents(entries)] == ["wp_20261220-020000.gsbackup"]
    vus = entrees_reconstruction(entries, {
        "/mnt/sauvegardes/wp/wp_20261221-090000.partiel.gsbackup": ["maria-all_x.sql.gz"]})
    assert vus == []


def test_paquet_illisible_jamais_pris_pour_vide():
    paquet = "/mnt/sauvegardes/wp/wp_x.gsbackup"
    assert lire_listings_paquets(f"@@@PAQUET {paquet}\n@@@PAQUET-ILLISIBLE\n") == {}


def test_demarrage_stack_sautee_si_donnees_a_moitie():
    assert build_demarrer_stack_cmd("/opt/stacks/wp", []) == "cd /opt/stacks/wp && docker compose up -d"
    cmd = build_demarrer_stack_cmd("/opt/stacks/wp", ["wp-db"])
    assert "wp-db" in cmd and "docker compose up -d" in cmd and "exit 0" in cmd


# -------------------------------------------------- paquet local (G3)
def test_place_verifiee_avant_extraction():
    cmd = build_place_extraction_cmd("/home/u/x.gsbackup", "/home/u/import")
    assert "df -Pk" in cmd and "stat -c %s" in cmd and "Place insuffisante" in cmd


# -------------------------------------- sauvegarde locale de nuit (M8)
class _Arch:
    conteneur = "wp"


class _Base:
    conteneur = "wp-db"


class _Source:
    archive = _Arch()
    base_maria = _Base()
    base = None


def test_conteneurs_source():
    assert rs.conteneurs_source(_Source()) == ["wp", "wp-db"]


@avec_sh
def test_fonction_marque_perimee_si_redemarre(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    faux = bin_ / "docker"
    faux.write_text('#!/bin/sh\necho "$FAUX_DEMARRAGE"\n')
    faux.chmod(0o755)
    dossier = tmp_path / rs.DOSSIER_CONTENEURS
    dossier.mkdir(parents=True)
    (dossier / "wp").touch()
    os.utime(dossier / "wp", (1_800_000_000, 1_800_000_000))
    script = rs.fonction_shell_marque() + "\nrestauration_inachevee wp"
    env = {"PATH": f"{bin_}:{os.environ['PATH']}"}
    # Démarré AVANT la marque : elle vaut, la source est sautée.
    env["FAUX_DEMARRAGE"] = "2020-01-01T00:00:00Z"
    assert _lancer(script, tmp_path, env).returncode == 0
    assert (dossier / "wp").exists()
    # Redémarré APRÈS : périmée, retirée, la sauvegarde reprend.
    env["FAUX_DEMARRAGE"] = "2030-01-01T00:00:00Z"
    assert _lancer(script, tmp_path, env).returncode == 1
    assert not (dossier / "wp").exists()


@avec_sh
def test_marque_gardee_apres_un_redemarrage_du_serveur(tmp_path):
    """Contre-relecture du lot 1 (M2) : un conteneur relancé par Docker au
    démarrage du serveur n'a été vérifié par personne, la marque reste. Un
    conteneur absent ne la retire pas non plus."""
    import time
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    faux = bin_ / "docker"
    faux.write_text('#!/bin/sh\n[ -n "$FAUX_DEMARRAGE" ] || exit 1\necho "$FAUX_DEMARRAGE"\n')
    faux.chmod(0o755)
    # Pas de dockerd ici : le démarrage du serveur (/proc/uptime) sert de repère.
    (bin_ / "pidof").write_text("#!/bin/sh\nexit 1\n")
    (bin_ / "pidof").chmod(0o755)
    dossier = tmp_path / rs.DOSSIER_CONTENEURS
    dossier.mkdir(parents=True)
    (dossier / "wp").touch()
    os.utime(dossier / "wp", (1_000_000_000, 1_000_000_000))
    script = rs.fonction_shell_marque() + "\nrestauration_inachevee wp"
    debut = int(time.time() - float(open("/proc/uptime").read().split()[0]))
    juste_apres = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(debut + 30))
    env = {"PATH": f"{bin_}:{os.environ['PATH']}", "FAUX_DEMARRAGE": juste_apres}
    assert _lancer(script, tmp_path, env).returncode == 0
    assert (dossier / "wp").exists()
    env["FAUX_DEMARRAGE"] = ""          # conteneur absent : docker inspect échoue
    assert _lancer(script, tmp_path, env).returncode == 0
    assert (dossier / "wp").exists()


@avec_sh
def test_preparation_notee_puis_reprise_par_l_ecriture(tmp_path):
    """Contre-relecture du lot 1 (M4) : la marque existe dès avant les arrêts
    et la maintenance ; l'écriture la réécrit (même identifiant)."""
    suivi = rs.Suivi("Nextcloud", ("nextcloud",), ("nextcloud-db",), "nextcloud", "", ID)
    assert _lancer(rs.build_marquer_preparation_cmd(suivi), tmp_path).returncode == 0
    lu = rs.lire_marques(_lancer(rs.build_lire_cmd(), tmp_path).stdout)
    assert [m.etat for m in lu] == ["preparation"]
    assert lu[0].relancer == ("nextcloud-db",) and lu[0].maintenance == "nextcloud"
    assert not (tmp_path / rs.DOSSIER_CONTENEURS / "nextcloud").exists()
    message = rs.message_marque(lu[0])
    assert "AVANT d'écrire" in message and "nextcloud-db" in message
    assert _lancer(rs.envelopper_ecriture("true", suivi), tmp_path).returncode == 0
    lu = rs.lire_marques(_lancer(rs.build_lire_cmd(), tmp_path).stdout)
    assert [m.etat for m in lu] == ["ecrite"]


@avec_sh
def test_ecriture_refusee_si_une_autre_ecrit_encore(tmp_path):
    """Contre-relecture du lot 1 (M3) : deux écritures sur un même conteneur,
    jamais ; un autre conteneur n'est pas gêné."""
    dossier = tmp_path / rs.DOSSIER_MARQUES
    dossier.mkdir(parents=True)
    (dossier / (rs.PREFIXE_MARQUE + "20261221-100000-aaaaaa")).write_text(
        f"etat=en-cours\nconteneurs=wp wp-db\npid={os.getpid()}\n")
    meme = rs.Suivi("WordPress", ("wp-db",), (), "", "", ID)
    r = _lancer(rs.envelopper_ecriture("echo ecrit", meme), tmp_path)
    assert r.returncode == rs.CODE_AUTRE_ECRITURE
    assert "ecrit" not in r.stdout and "autre restauration" in r.stderr
    assert not (dossier / (rs.PREFIXE_MARQUE + ID)).exists()
    autre = rs.Suivi("Kuma", ("kuma",), (), "", "", ID)
    assert _lancer(rs.envelopper_ecriture("true", autre), tmp_path).returncode == 0
