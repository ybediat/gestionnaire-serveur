"""tests/test_ssh_stderr.py — remontée du stderr au journal.

Deux choses, sans Qt :
  * `_court_stderr` : extraction de la 1re ligne d'erreur exploitable + troncature ;
  * convention du service factice : une fixture qui échoue (code ≠ 0) livre son
    corps sur `stderr` (et non stdout), comme un vrai serveur.
"""
from core.ssh import FakeSshService, _court_stderr


# ------------------------------------------------------------ _court_stderr
def test_stderr_vide_renvoie_chaine_vide():
    assert _court_stderr("") == ""
    assert _court_stderr(None) == ""
    assert _court_stderr("   \n\t\n   ") == ""


def test_premiere_ligne_non_vide():
    assert _court_stderr("Permission denied") == "Permission denied"
    # Les lignes vides et les espaces de début sont ignorés/rognés.
    assert _court_stderr("\n\n  mkdir: erreur  \nseconde ligne") == "mkdir: erreur"


def test_ligne_courte_intacte():
    msg = "mkdir: cannot create directory: Read-only file system"
    assert _court_stderr(msg) == msg


def test_troncature_avec_ellipse():
    out = _court_stderr("x" * 500, limite=300)
    assert out.endswith("…")
    assert len(out) <= 301  # 300 caractères + l'ellipse


# ------------------------------------- convention fake : échec → corps sur stderr
def test_fixture_en_echec_porte_le_corps_sur_stderr(monkeypatch):
    monkeypatch.setattr(
        FakeSshService,
        "_match",
        staticmethod(lambda cmd: (True, "message d'erreur simulé", 1)),
    )
    res = FakeSshService().run("peu importe")
    assert res.exit_code == 1
    assert res.stdout == ""
    assert res.stderr == "message d'erreur simulé"


def test_fixture_en_succes_garde_le_corps_sur_stdout():
    # uname : fixture à code 0 → corps sur stdout, stderr vide (inchangé).
    res = FakeSshService().run("uname -a")
    assert res.exit_code == 0
    assert "Linux" in res.stdout
    assert res.stderr == ""
