"""Contre-relecture sécurité du 21/12/2026 (lot 2) : C1, C2, C3.

- C1 : le déverrouillage distant n'envoie plus la passphrase à une clé de
  dropbear jamais vue — il lève `CleDeverrouillageInconnue` et attend l'accord ;
- C2 : la phrase de passe d'une clé SSH protégée arrive jusqu'à la connexion
  de déverrouillage ;
- C3 : le client SFTP ne retient plus la première clé en silence, et le mot de
  passe ne part qu'après confirmation de l'empreinte.
"""
from __future__ import annotations

import base64

import paramiko
import pytest

from core import deverrouillage
from core import fichiers_distants as fd
from core.ssh import _KnownHostsStore


class _Cle:
    def __init__(self, graine: bytes, nom: str = "ssh-ed25519"):
        self._octets = b"\x00\x00\x00\x0b" + nom.encode() + graine
        self._nom = nom

    def get_name(self):
        return self._nom

    def get_base64(self):
        return base64.b64encode(self._octets).decode()


CLE_A = _Cle(b"A" * 32)
CLE_B = _Cle(b"B" * 32)


# ------------------------------------------------------------------ C1
def test_politique_refuse_une_cle_dropbear_inconnue(tmp_path):
    magasin = deverrouillage._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    politique = deverrouillage._PolitiqueDeverrouillage(magasin, 2222)
    with pytest.raises(deverrouillage.CleDeverrouillageInconnue) as info:
        politique.missing_host_key(None, "serveur", CLE_A)
    assert info.value.empreinte.startswith("SHA256:")
    assert info.value.index == "serveur:2222"
    assert magasin._load() == {}            # rien retenu sans accord


def test_cle_confirmee_retenue_puis_seule_acceptee(tmp_path):
    magasin = deverrouillage._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    approuvee = (CLE_A.get_name(), CLE_A.get_base64())
    deverrouillage._PolitiqueDeverrouillage(magasin, 2222, approuvee).missing_host_key(
        None, "serveur", CLE_A)
    deverrouillage._PolitiqueDeverrouillage(magasin, 2222).missing_host_key(
        None, "serveur", CLE_A)             # désormais connue
    with pytest.raises(paramiko.SSHException):
        deverrouillage._PolitiqueDeverrouillage(magasin, 2222).missing_host_key(
            None, "serveur", CLE_B)


def test_approbation_d_une_autre_cle_ne_vaut_rien(tmp_path):
    magasin = deverrouillage._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    approuvee = (CLE_B.get_name(), CLE_B.get_base64())
    with pytest.raises(deverrouillage.CleDeverrouillageInconnue):
        deverrouillage._PolitiqueDeverrouillage(magasin, 2222, approuvee).missing_host_key(
            None, "serveur", CLE_A)


def test_cle_epinglee_acceptee_sans_question(tmp_path):
    magasin = deverrouillage._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    magasin.epingler("serveur", 2222, [(CLE_A.get_name(), CLE_A.get_base64())])
    deverrouillage._PolitiqueDeverrouillage(magasin, 2222).missing_host_key(
        None, "serveur", CLE_A)


def test_deverrouiller_cle_inconnue_ne_part_pas(monkeypatch, tmp_path):
    """La clé inconnue est signalée par `cle_inconnue`, sans erreur de connexion."""
    magasin = deverrouillage._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    vus = {}

    def faux_connect(self, **kwargs):
        vus.update(kwargs)
        self._policy.missing_host_key(self, kwargs["hostname"], CLE_A)

    monkeypatch.setattr(paramiko.SSHClient, "connect", faux_connect)
    monkeypatch.setattr(deverrouillage, "charger_cle_privee", lambda *a: vus.update(cle=a))
    cible = deverrouillage.CibleDeverrouillage("serveur", 2222, "root", "/tmp/cle")
    service = deverrouillage.Deverrouillage(cible, magasin, phrase_cle="phrase")
    ok, _message, connexion = service.deverrouiller("passphrase-du-disque")
    assert (ok, connexion) == (False, False)
    assert service.cle_inconnue is not None
    assert vus["cle"] == ("/tmp/cle", "phrase")     # C2 : la phrase de la clé est transmise


# ------------------------------------------------------------------ C2
def test_fabrique_transmet_phrase_et_approbation():
    cible = deverrouillage.CibleDeverrouillage("x", 2222, "root", "/tmp/cle")
    service = deverrouillage.make_deverrouillage(False, cible, phrase_cle="p",
                                                 cle_approuvee=("t", "b"))
    assert service._phrase_cle == "p" and service._cle_approuvee == ("t", "b")
    assert isinstance(deverrouillage.make_deverrouillage(True, cible, phrase_cle="p"),
                      deverrouillage.FakeDeverrouillage)


# ------------------------------------------------------------------ C3
class _FauxTransport:
    auth = []

    def __init__(self, _sock):
        self.banner_timeout = 0

    def start_client(self, timeout=None):
        pass

    def get_remote_server_key(self):
        return CLE_A

    def auth_password(self, utilisateur, mdp):
        _FauxTransport.auth.append((utilisateur, mdp))

    def close(self):
        pass


class _FauxCanal:
    def settimeout(self, _t):
        pass


class _FauxSftp:
    def get_channel(self):
        return _FauxCanal()


@pytest.fixture
def faux_reseau(monkeypatch):
    import socket

    _FauxTransport.auth = []
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: object())
    monkeypatch.setattr(paramiko, "Transport", _FauxTransport)
    monkeypatch.setattr(paramiko.SFTPClient, "from_transport", lambda _t: _FauxSftp())


def test_sftp_inconnu_demande_avant_le_mot_de_passe(tmp_path, faux_reseau):
    magasin = _KnownHostsStore(str(tmp_path / "known_hosts.json"))
    c = fd.Connexion("id", "Essai", "sftp", "hote", 2022, "moi")
    with pytest.raises(fd.CleSftpInconnue) as info:
        fd.ClientSftp(c, magasin=magasin).connecter("secret")
    assert _FauxTransport.auth == []           # le mot de passe n'est pas parti
    assert info.value.empreinte.startswith("SHA256:")
    assert magasin.connue("hote:2022") is None
    assert isinstance(info.value, fd.ErreurFichiers)


def test_sftp_cle_confirmee_puis_connue(tmp_path, faux_reseau):
    magasin = _KnownHostsStore(str(tmp_path / "known_hosts.json"))
    c = fd.Connexion("id", "Essai", "sftp", "hote", 2022, "moi")
    approuvee = (CLE_A.get_name(), CLE_A.get_base64())
    fd.ClientSftp(c, magasin=magasin, cle_approuvee=approuvee).connecter("secret")
    assert _FauxTransport.auth == [("moi", "secret")]
    fd.ClientSftp(c, magasin=magasin).connecter("secret")    # connue : sans question
    assert len(_FauxTransport.auth) == 2
