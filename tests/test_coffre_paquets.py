"""Tests des versions rapatriées (core/coffre_paquets.py) : liste et suppression."""
from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

from core import coffre_paquets as cp
from core import coffre_restic as cr
from core.fake_fixtures import FIXTURES, load_fixture_body

SH = shutil.which("sh")
TS = "20261220-043000"
NOM = f"coffre-app_{TS}"


def _factice(cmd):
    for motif, corps, code in FIXTURES:
        if re.search(motif, cmd):
            return (load_fixture_body(corps) if str(corps).startswith("fichier:") else corps), code
    raise AssertionError(cmd)


def test_lire_liste_recent_d_abord_et_bruit_ignore():
    paquets = cp.lire_liste(
        f"bruit\n2048\tcoffre-app_20261218-010203\tcoffre-app_20261218-010203.manifest.json\r\n"
        f"10\t{NOM}\t{NOM}.manifest.json\n"
        f"5\t.coffre-app_20261219-010203.rapatrie-part\t\n"
        f"7\tcoffre-opencloud\tcoffre-opencloud_20261217-010203.manifest.json\n"
        "9\t../etc\t\n9\tautre\t\n")
    assert [p.ts[:8] for p in paquets] == ["20261220", "20261219", "20261218", "20261217"]
    assert paquets[0].libelle == "app — 20/12/2026 à 04:30" and paquets[0].octets == 10240
    assert "incomplet" in paquets[1].libelle and "19/12/2026" in paquets[1].libelle
    assert paquets[3].libelle.startswith("opencloud — 17/12/2026")   # ancien nommage


def test_version_incomplete_seule_ou_en_dernier():
    # La commande liste les incomplètes en dernier, sans manifeste.
    incomplet = f"5\t.{NOM}.rapatrie-part\t\n"
    assert [p.nom for p in cp.lire_liste(incomplet)] == [f".{NOM}.rapatrie-part"]
    assert len(cp.lire_liste(f"1\tcoffre-b_{TS}\tcoffre-b_{TS}.manifest.json\n" + incomplet)) == 2


@pytest.mark.parametrize("nom", ["", "..", "../x", "autre", "coffre-a/b", "coffre-a b", "coffre-a;b",
                                 ".coffre-a", "coffre-*", "coffre-A"])
def test_supprimer_refuse_un_nom_douteux(nom):
    with pytest.raises(ValueError):
        cp.build_supprimer_cmd("/mnt/s", nom)


@pytest.mark.parametrize("dossier", ["", "/", "relatif", "/mnt/a;b"])
def test_destination_douteuse_refusee(dossier):
    with pytest.raises(ValueError):
        cp.build_supprimer_cmd(dossier, NOM)
    with pytest.raises(ValueError):
        cp.build_lister_cmd(dossier)


def test_commande_bornee():
    cmd = cp.build_supprimer_cmd("/mnt/s", NOM)
    assert cr.FICHIER_VERROU in cmd and "/mnt/s/coffre-rapatrie" in cmd
    assert "rm -r" not in cmd and "rm -f" not in cmd


def test_reponses_factices():
    corps, code = _factice(cp.build_lister_cmd("/mnt/sauvegardes"))
    assert code == 0 and len(cp.lire_liste(corps)) == 2
    assert _factice(cp.build_supprimer_cmd("/mnt/sauvegardes", NOM)) == ("", 0)


def test_messages():
    assert cp.message_suppression(0)[1] == "reussite"
    assert "occupé" in cp.message_suppression(cr.CODE_DEJA_EN_COURS)[0]
    for code in (1, -1, cp.CODE_CONTENU_INATTENDU):
        assert cp.message_suppression(code)[1] == "probleme"


# ------------------------------------------------ exécuté pour de vrai (sh)
def _jouer(tmp_path, cmd, verrou_pris=False):
    outils = tmp_path / "outils"
    outils.mkdir(exist_ok=True)
    flock = outils / "flock"
    flock.write_text(f"#!/bin/sh\nexit {int(verrou_pris)}\n", encoding="utf-8", newline="\n")
    flock.chmod(0o755)
    (tmp_path / ".coffre-hors-site").mkdir(exist_ok=True)
    env = dict(os.environ, HOME=tmp_path.as_posix(),
               PATH=f"{outils}{os.pathsep}{os.environ.get('PATH', '')}")
    # Destination relative au dossier d'essai (pas de /mnt sur le poste de test).
    return subprocess.run(["sh", "-c", cmd.replace("/mnt/s/", "s/")], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=30)


def _paquet(tmp_path, nom=NOM, ts=TS):
    dossier = tmp_path / "s" / "coffre-rapatrie" / nom
    dossier.mkdir(parents=True)
    for f in (f"coffre-app_{ts}.tar.gz", f"all_{ts}.sql.gz", f"coffre-app_{ts}.manifest.json",
              f"coffre-app_{ts}.sha256"):
        (dossier / f).write_text("x", encoding="utf-8")
    return dossier


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_supprime_une_version_et_laisse_les_autres(tmp_path):
    vise, autre = _paquet(tmp_path), _paquet(tmp_path, "coffre-app_20261219-043000", "20261219-043000")
    liste = cp.lire_liste(_jouer(tmp_path, cp.build_lister_cmd("/mnt/s").replace("/mnt/s", "s")).stdout)
    assert [p.nom for p in liste] == [vise.name, autre.name] and liste[0].manifeste
    res = _jouer(tmp_path, cp.build_supprimer_cmd("/mnt/s", NOM))
    assert res.returncode == 0, res.stderr
    assert [p.name for p in vise.parent.iterdir()] == [autre.name]
    assert len(list(autre.iterdir())) == 4
    assert _jouer(tmp_path, cp.build_supprimer_cmd("/mnt/s", NOM)).returncode == cp.CODE_PAQUET_ABSENT


@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("ajout", ["a-moi.txt", f"notes_{TS}.txt", "all_20200101-000000.sql.gz",
                                   "sous-dossier", "verrou"])
def test_ne_supprime_rien_au_moindre_doute(tmp_path, ajout):
    dossier = _paquet(tmp_path)
    if ajout == "sous-dossier":
        (dossier / f"d_{TS}").mkdir()
    elif ajout != "verrou":
        (dossier / ajout).write_text("?", encoding="utf-8")
    avant = sorted(p.name for p in dossier.iterdir())
    res = _jouer(tmp_path, cp.build_supprimer_cmd("/mnt/s", NOM), verrou_pris=ajout == "verrou")
    assert res.returncode == (cr.CODE_DEJA_EN_COURS if ajout == "verrou" else cp.CODE_CONTENU_INATTENDU)
    assert sorted(p.name for p in dossier.iterdir()) == avant


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_supprime_le_reste_d_un_essai_coupe_et_l_ancien_nommage(tmp_path):
    for nom in (f".{NOM}.rapatrie-part", "coffre-app"):
        dossier = _paquet(tmp_path, nom)
        assert _jouer(tmp_path, cp.build_supprimer_cmd("/mnt/s", nom)).returncode == 0
        assert not dossier.exists()


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_supprime_tous_les_fichiers_qu_un_rapatriement_ecrit(tmp_path):
    dossier = _paquet(tmp_path)
    for f in (f"maria-all_{TS}.sql.gz", f"{NOM}.stack.tar.gz", f".{NOM}.sha256.part"):
        (dossier / f).write_text("x", encoding="utf-8")
    assert _jouer(tmp_path, cp.build_supprimer_cmd("/mnt/s", NOM)).returncode == 0
    assert not dossier.exists()


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_ancien_dossier_a_deux_dates_refuse(tmp_path):
    dossier = _paquet(tmp_path, "coffre-app")
    (dossier / "coffre-app_20261219-010203.tar.gz").write_text("x", encoding="utf-8")
    res = _jouer(tmp_path, cp.build_supprimer_cmd("/mnt/s", "coffre-app"))
    assert res.returncode == cp.CODE_CONTENU_INATTENDU and len(list(dossier.iterdir())) == 5


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_liste_vide_si_rien_n_a_ete_rapatrie(tmp_path):
    res = _jouer(tmp_path, cp.build_lister_cmd("/mnt/s").replace("/mnt/s", "s"))
    assert res.returncode == 0 and cp.lire_liste(res.stdout) == []


def test_nom_du_fichier_unique():
    paquet, = cp.lire_liste(f"10\t{NOM}.gsbackup\t{NOM}.gsbackup\n")
    assert paquet.libelle == "app — 20/12/2026 à 04:30" and paquet.ts == TS
    for mauvais in ("coffre-app.gsbackup", "app_20261220-043000.gsbackup", f"{NOM}.gsbackup/x"):
        with pytest.raises(ValueError):
            cp.build_supprimer_cmd("/mnt/s", mauvais)
    assert _factice(cp.build_supprimer_cmd("/mnt/s", f"{NOM}.gsbackup")) == ("", 0)


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_fichier_unique_liste_puis_supprime_seul(tmp_path):
    ancien = _paquet(tmp_path)
    for ts in (TS, "20261219-043000"):
        (ancien.parent / f"coffre-app_{ts}.gsbackup").write_text("x" * 5000, encoding="utf-8")
    liste = cp.lire_liste(_jouer(tmp_path, cp.build_lister_cmd("/mnt/s").replace("/mnt/s", "s")).stdout)
    assert {p.nom for p in liste} == {NOM, f"{NOM}.gsbackup", "coffre-app_20261219-043000.gsbackup"}
    cmd = cp.build_supprimer_cmd("/mnt/s", f"{NOM}.gsbackup")
    assert _jouer(tmp_path, cmd, verrou_pris=True).returncode == cr.CODE_DEJA_EN_COURS
    assert _jouer(tmp_path, cmd).returncode == 0
    assert {p.name for p in ancien.parent.iterdir()} == {NOM, "coffre-app_20261219-043000.gsbackup"}
    assert _jouer(tmp_path, cmd).returncode == cp.CODE_PAQUET_ABSENT
