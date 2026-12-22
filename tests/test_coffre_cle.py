"""Tests de core/coffre_cle.py : clé du tunnel du coffre hors-site (lire,
vérifier sur le second serveur, changer, couper) et réponses factices."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from core import coffre_cle as cc
from core import coffre_restic as cr
from core.fake_fixtures import FIXTURES, FIXTURES_DIR, load_fixture_body

SH = shutil.which("sh")
FLOCK = shutil.which("flock")


def _fixture(nom: str) -> str:
    with open(os.path.join(FIXTURES_DIR, nom), encoding="utf-8") as fh:
        return fh.read()


CLE = cc.lire_cle(_fixture("coffre_cle.txt"))
NEUVE = _fixture("coffre_cle_neuve.txt").strip()
CIBLE = cr.CibleCoffre("192.168.1.20")


def _reponse_factice(cmd: str):
    for motif, spec, code in FIXTURES:
        if re.search(motif, cmd):
            return load_fixture_body(spec), code
    return None


# ------------------------------------------------------------------ lecture
def test_lire_cle_fixture():
    assert CLE.publique.startswith("ssh-ed25519 ")
    assert CLE.empreinte.startswith("SHA256:")
    assert CLE.epoch == 1797300000
    assert not CLE.neuve_restee


def test_lire_cle_absente_ou_reste_de_changement():
    vide = cc.lire_cle("")
    assert vide.publique == "" and vide.empreinte == "" and vide.epoch is None
    reste = cc.lire_cle("@@@COFFRE-CLE pub\n@@@COFFRE-CLE date\n\n@@@COFFRE-CLE neuve\noui\n")
    assert reste.neuve_restee and reste.publique == ""


def test_commande_lecture_sans_cle_privee():
    cmd = cc.build_lire_cle_cmd()
    assert "cat \"$HOME\"/.coffre-hors-site/id_tunnel.pub" in cmd
    assert "cat \"$HOME\"/.coffre-hors-site/id_tunnel " not in cmd + " "
    assert "cat \"$HOME\"/.coffre-hors-site/id_tunnel 2" not in cmd


def test_blob_cle():
    ligne = _fixture("coffre_cle_autorisees.txt")
    assert cc.blob_cle(ligne) == cc.blob_cle(CLE.publique) != ""
    assert cc.blob_cle("ssh-ed25519 abimee") == ""
    assert cc.blob_cle("ssh-rsa AAAAB3NzaC1yc2E x") == ""


# ------------------------------------------------------- second serveur
def test_verdict_meme_cle():
    phrase, niveau = cc.verdict_second(CLE, 0, _fixture("coffre_cle_autorisees.txt"))
    assert niveau == "reussite" and "seulement elle" in phrase


def test_verdict_deux_cles():
    texte = _fixture("coffre_cle_autorisees.txt") + cr.ligne_authorized_keys(NEUVE)
    assert cc.verdict_second(CLE, 0, texte)[1] == "info"


def test_verdict_autre_cle():
    phrase, niveau = cc.verdict_second(CLE, 0, cr.ligne_authorized_keys(NEUVE))
    assert niveau == "probleme" and "AUTRE" in phrase


@pytest.mark.parametrize("code,sortie", [
    (0, ""), (0, "# ligne commentée\n"),
    (1, "cat: /home/resticdrop/.ssh/authorized_keys: No such file or directory"),
])
def test_verdict_cle_coupee(code, sortie):
    phrase, niveau = cc.verdict_second(CLE, code, sortie)
    assert niveau == "probleme" and phrase.startswith("Clé coupée")


def test_verdict_lecture_impossible():
    assert cc.verdict_second(CLE, 1, "sudo: a password is required")[0].startswith("Lecture impossible")


def test_ecrire_autorisees_lignes_restreintes():
    cmd = cc.build_ecrire_autorisees_cmd([CLE.publique, NEUVE])
    assert cmd.startswith("sudo sh -c ")
    assert cmd.count('restrict,port-forwarding,permitopen="127.0.0.1:8000",command="/bin/false"') == 2
    assert "mv -f" in cmd and "chmod 600" in cmd and "chown resticdrop:resticdrop" in cmd
    with pytest.raises(ValueError):
        cc.build_ecrire_autorisees_cmd(["ssh-rsa AAAAB3NzaC1yc2E x"])


def test_couper_vide_le_fichier():
    import shlex

    script = shlex.split(cc.build_couper_cmd())[-1]
    assert "printf '%s' '' >" in script
    assert "ssh-ed25519" not in script


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_scripts_second_serveur_syntaxe_sh():
    for cmd in (cc.build_ecrire_autorisees_cmd([CLE.publique, NEUVE]), cc.build_couper_cmd()):
        script = cmd[len("sudo "):]
        resultat = subprocess.run([SH, "-n", "-c", script], capture_output=True, text=True)
        assert resultat.returncode == 0, resultat.stderr


# --------------------------------------------------------- principal
def test_commandes_principal_passent_la_garde():
    """Aucune commande du principal ne peut oublier ni effacer de dossier."""
    for cmd in (cc.build_lire_cle_cmd(), cc.build_generer_neuve_cmd(),
                cc.build_tester_cle_cmd(CIBLE, True), cc.build_tester_cle_cmd(CIBLE, False),
                cc.build_basculer_cmd(), cc.build_abandonner_neuve_cmd()):
        assert cr.verifier_commande_principal(cmd) == cmd


def test_essai_de_cle():
    neuve = cc.build_tester_cle_cmd(CIBLE, neuve=True)
    actuelle = cc.build_tester_cle_cmd(CIBLE, neuve=False)
    assert "id_tunnel.neuve" in neuve and "id_tunnel.neuve" not in actuelle
    for cmd in (neuve, actuelle):
        assert "StrictHostKeyChecking=yes" in cmd and "BatchMode=yes" in cmd
        assert " -L " not in cmd and cmd.endswith("resticdrop@192.168.1.20 true")
    assert cc.cle_acceptee(1) and cc.cle_acceptee(0) and not cc.cle_acceptee(255)


def test_abandon_ne_retire_que_la_nouvelle_cle():
    cmd = cc.build_abandonner_neuve_cmd()
    assert cmd.startswith("rm -f -- ") and "-r" not in cmd
    assert cmd.count("id_tunnel.neuve") == 2


@pytest.mark.skipif(SH is None or FLOCK is None or os.name == "nt", reason="sh ou flock absent")
def test_bascule_reelle_et_verrou():
    with tempfile.TemporaryDirectory() as maison:
        dossier = Path(maison) / ".coffre-hors-site"
        dossier.mkdir()
        for nom, contenu in (("id_tunnel", "ancienne"), ("id_tunnel.pub", "ancienne.pub"),
                             ("id_tunnel.neuve", "neuve"), ("id_tunnel.neuve.pub", "neuve.pub")):
            (dossier / nom).write_text(contenu)
        env = dict(os.environ, HOME=maison)
        # Un envoi tient le verrou : refus, rien ne bouge.
        import fcntl

        with open(dossier / "envoi.lock", "w") as verrou:
            fcntl.flock(verrou, fcntl.LOCK_EX)
            res = subprocess.run([SH, "-c", cc.build_basculer_cmd()], env=env)
            assert res.returncode == cc.CODE_ENVOI_EN_COURS
            assert (dossier / "id_tunnel").read_text() == "ancienne"
            fcntl.flock(verrou, fcntl.LOCK_UN)
        res = subprocess.run([SH, "-c", cc.build_basculer_cmd()], env=env)
        assert res.returncode == 0
        assert (dossier / "id_tunnel").read_text() == "neuve"
        assert (dossier / "id_tunnel.pub").read_text() == "neuve.pub"
        assert not (dossier / "id_tunnel.neuve").exists()


# ---------------------------------------------------------- simulation
def test_reponses_factices():
    attendus = [
        (cc.build_lire_cle_cmd(), _fixture("coffre_cle.txt"), 0),
        ("sudo -S -p '' cat /home/resticdrop/.ssh/authorized_keys",
         _fixture("coffre_cle_autorisees.txt"), 0),
        ("sudo -S -p ''" + cc.build_ecrire_autorisees_cmd([CLE.publique])[len("sudo"):], "", 0),
        (cc.build_generer_neuve_cmd(), _fixture("coffre_cle_neuve.txt"), 0),
        (cc.build_tester_cle_cmd(CIBLE, True), "", 1),
        (cc.build_basculer_cmd(), "", 0),
        (cc.build_abandonner_neuve_cmd(), "", 0),
    ]
    for cmd, corps, code in attendus:
        assert _reponse_factice(cmd) == (corps, code), cmd
    # La fixture du second serveur accepte la clé de la fixture du principal.
    assert cc.verdict_second(CLE, 0, _fixture("coffre_cle_autorisees.txt"))[1] == "reussite"


def test_preparer_sudo_memoire_separee():
    """Le mot de passe du second serveur ne touche pas celui du principal."""
    from ui import helpers

    avant = dict(helpers._MDP_SUDO)
    memoire = {"valeur": "secret-second"}
    cmd, stdin = helpers.preparer_sudo(None, cc.build_lire_autorisees_cmd(), None, memoire=memoire)
    assert cmd == "sudo -S -p '' cat /home/resticdrop/.ssh/authorized_keys"
    assert stdin == "secret-second\n"
    assert helpers._MDP_SUDO == avant
