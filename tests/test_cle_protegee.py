"""Clé SSH du PC protégée par une phrase de passe (relecture sécurité du 21/12/2026).

Avant, l'appli ne passait jamais de phrase à paramiko : une clé protégée ne
servait à rien, donc personne n'en mettait. Désormais la phrase est demandée
une fois par session et passée à la connexion.
"""
from __future__ import annotations

import paramiko
import pytest

from core import ssh as ssh_mod
from core.cles_ssh import cle_privee_chiffree, generer_paire_ed25519


def test_cle_privee_chiffree(tmp_path):
    nue, publique = generer_paire_ed25519(str(tmp_path / "nue"), "test", "")
    protegee, _ = generer_paire_ed25519(str(tmp_path / "protegee"), "test", "secret")
    assert not cle_privee_chiffree(nue)
    assert cle_privee_chiffree(protegee)
    assert not cle_privee_chiffree(str(tmp_path / "absente"))
    assert not cle_privee_chiffree("")


def _connexion_enregistree(monkeypatch):
    vu = {}

    def faux_connect(self, **kwargs):
        vu.update(kwargs)

    monkeypatch.setattr(paramiko.SSHClient, "connect", faux_connect)
    monkeypatch.setattr(ssh_mod, "_run_with_timeout", lambda f, _t: f())
    return vu


def test_phrase_juste_ouvre_la_cle(tmp_path, monkeypatch):
    protegee, publique = generer_paire_ed25519(str(tmp_path / "protegee"), "test", "secret")
    vu = _connexion_enregistree(monkeypatch)
    ssh_mod.SshService()._do_connect("hote", 22, "moi", protegee, "secret")
    assert vu["pkey"].get_base64() == publique.split()[1]     # clé chargée, donc ouverte
    assert "password" not in vu


def test_phrase_fausse_est_un_refus_d_authentification(tmp_path, monkeypatch):
    protegee, _ = generer_paire_ed25519(str(tmp_path / "protegee"), "test", "secret")
    _connexion_enregistree(monkeypatch)
    with pytest.raises(paramiko.AuthenticationException):
        ssh_mod.SshService()._do_connect("hote", 22, "moi", protegee, "fausse")
    assert ssh_mod.est_echec_auth(paramiko.AuthenticationException("x"))


def test_cle_nue_sans_phrase_inchangee(tmp_path, monkeypatch):
    nue, publique = generer_paire_ed25519(str(tmp_path / "nue"), "test", "")
    vu = _connexion_enregistree(monkeypatch)
    ssh_mod.SshService()._do_connect("hote", 22, "moi", nue, None)
    assert vu["pkey"].get_base64() == publique.split()[1] and "password" not in vu
