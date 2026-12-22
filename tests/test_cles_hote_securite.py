"""Clés d'hôte : relecture sécurité du 21/12/2026.

- M1 : les clés de dropbear sont lues sur le serveur et épinglées avant le
  premier déverrouillage (la passphrase ne part plus vers la première clé venue) ;
- M2 : une liste de clés perdue (fichier illisible) ne réapprend rien en silence ;
- M6 : la première clé d'un serveur attend l'accord de l'utilisateur (empreinte).
"""
from __future__ import annotations

import base64
import json

import paramiko
import pytest

from core import deverrouillage, fichiers_proteges, redemarrage
from core.ssh import (
    CleHoteChangee,
    CleHoteInconnue,
    _KnownHostsStore,
    _TofuPolicy,
    empreinte_sha256,
)


class _Cle:
    """Clé d'hôte minimale (ce que paramiko passe aux politiques)."""

    def __init__(self, graine: bytes, nom: str = "ssh-ed25519"):
        self._octets = b"\x00\x00\x00\x0b" + nom.encode() + graine
        self._nom = nom

    def get_name(self):
        return self._nom

    def asbytes(self):
        return self._octets

    def get_base64(self):
        return base64.b64encode(self._octets).decode()


CLE_A = _Cle(b"A" * 32)
CLE_B = _Cle(b"B" * 32)


@pytest.fixture(autouse=True)
def _sans_renommage_de_session(monkeypatch):
    # Les mises de côté d'autres tests ne doivent pas déborder ici.
    monkeypatch.setattr(fichiers_proteges, "_renommages", [])


# ── M1 : dropbear ─────────────────────────────────────────────────────────────
def test_detection_dropbear_lit_les_cles_d_hote():
    cmd = redemarrage.build_detect_dropbear_cmd()
    assert "dropbearkey -y -f" in cmd
    assert "HOTE" in cmd
    assert cmd.startswith("sudo sh -c ")


def test_parse_cles_hote_dropbear_ignore_le_reste():
    sortie = (
        "PRET\nPORT 2222\n"
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc moi@pc\n"
        f"HOTE ssh-ed25519 {CLE_A.get_base64()} root@serveur\n"
        f"HOTE ssh-ed25519 {CLE_A.get_base64()} root@serveur\n"
        "HOTE ssh-dss AAAA root@serveur\n"
        "HOTE ssh-ed25519 pas;du;base64 root@serveur\n"
    )
    assert redemarrage.parse_cles_hote_dropbear(sortie) == [("ssh-ed25519", CLE_A.get_base64())]


def test_cles_d_hote_pas_prises_pour_des_cles_autorisees():
    sortie = f"PRET\nHOTE ssh-ed25519 {CLE_A.get_base64()} root@serveur\n"
    assert "HOTE" not in redemarrage._lignes_de_cles(sortie)


def test_magasin_dropbear_epingle_refuse_toute_autre_cle(tmp_path):
    magasin = deverrouillage._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    assert deverrouillage.epingler_cles_hote(
        ["serveur", "serveur", ""], 2222, [("ssh-ed25519", CLE_A.get_base64())], magasin)
    magasin.verify_or_add("serveur", 2222, CLE_A)
    with pytest.raises(paramiko.SSHException):
        magasin.verify_or_add("serveur", 2222, CLE_B)
    # Rien de nouveau : pas de réécriture.
    assert not magasin.epingler("serveur", 2222, [("ssh-ed25519", CLE_A.get_base64())])


def test_magasin_dropbear_epinglage_remplace_un_ancien_tofu(tmp_path):
    chemin = tmp_path / "kh_unlock.json"
    magasin = deverrouillage._MagasinClesDeverrouillage(str(chemin))
    magasin.verify_or_add("serveur", 2222, CLE_B)          # ancien TOFU
    magasin.epingler("serveur", 2222, [("ssh-ed25519", CLE_A.get_base64())])
    magasin.verify_or_add("serveur", 2222, CLE_A)
    with pytest.raises(paramiko.SSHException):
        magasin.verify_or_add("serveur", 2222, CLE_B)


def test_magasin_dropbear_liste_perdue_refuse(tmp_path):
    chemin = tmp_path / "kh_unlock.json"
    (tmp_path / "kh_unlock.json.illisible-21-12-2026").write_text("{}")
    magasin = deverrouillage._MagasinClesDeverrouillage(str(chemin))
    with pytest.raises(paramiko.SSHException):
        magasin.verify_or_add("serveur", 2222, CLE_A)
    assert not chemin.exists()


# ── M2 : liste perdue ────────────────────────────────────────────────────────
def test_fichier_mis_de_cote(tmp_path):
    chemin = str(tmp_path / "known_hosts.json")
    assert not fichiers_proteges.fichier_mis_de_cote(chemin)
    (tmp_path / "known_hosts.json.illisible-21-12-2026").write_text("x")
    assert fichiers_proteges.fichier_mis_de_cote(chemin)
    # Recréé depuis : redevient normal (aux lancements suivants).
    (tmp_path / "known_hosts.json").write_text(json.dumps({}))
    assert not fichiers_proteges.fichier_mis_de_cote(chemin)


def test_fichier_mis_de_cote_pendant_la_session(tmp_path, monkeypatch):
    chemin = str(tmp_path / "known_hosts.json")
    (tmp_path / "known_hosts.json").write_text("{}")
    monkeypatch.setattr(fichiers_proteges, "_renommages", [chemin + ".illisible-21-12-2026"])
    assert fichiers_proteges.fichier_mis_de_cote(chemin)


def test_known_hosts_perdu_refuse_meme_en_tofu(tmp_path):
    (tmp_path / "known_hosts.json.illisible-21-12-2026").write_text("x")
    magasin = _KnownHostsStore(str(tmp_path / "known_hosts.json"))
    with pytest.raises(CleHoteInconnue) as exc:
        magasin.verify_or_add("serveur:22", CLE_A, accepter_inconnue=True)
    assert exc.value.perdu
    assert exc.value.empreinte == empreinte_sha256(CLE_A)


# ── M6 : première connexion ──────────────────────────────────────────────────
def test_premiere_cle_attend_l_accord(tmp_path):
    magasin = _KnownHostsStore(str(tmp_path / "known_hosts.json"))
    with pytest.raises(CleHoteInconnue) as exc:
        magasin.verify_or_add("serveur:22", CLE_A, accepter_inconnue=False)
    assert not exc.value.perdu
    assert exc.value.empreinte.startswith("SHA256:")
    assert magasin._load() == {}


def test_tofu_historique_garde_sans_demande(tmp_path):
    magasin = _KnownHostsStore(str(tmp_path / "known_hosts.json"))
    magasin.verify_or_add("serveur:22", CLE_A)
    magasin.verify_or_add("serveur:22", CLE_A)
    with pytest.raises(CleHoteChangee) as exc:
        magasin.verify_or_add("serveur:22", CLE_B)
    assert empreinte_sha256(CLE_B) in str(exc.value)


def test_cle_approuvee_retenue_seulement_si_identique(tmp_path):
    magasin = _KnownHostsStore(str(tmp_path / "known_hosts.json"))
    approuvees = {"serveur:22": (CLE_A.get_name(), CLE_A.get_base64())}
    politique = _TofuPolicy(magasin, 22, accepter_inconnue=False, approuvees=approuvees)
    # Une autre clé que celle montrée : on redemande.
    with pytest.raises(CleHoteInconnue):
        politique.missing_host_key(None, "serveur", CLE_B)
    politique.missing_host_key(None, "serveur", CLE_A)
    assert approuvees == {}
    magasin.verify_or_add("serveur:22", CLE_A, accepter_inconnue=False)


def test_empreinte_au_format_openssh():
    attendu = "SHA256:" + base64.b64encode(
        __import__("hashlib").sha256(CLE_A.asbytes()).digest()).decode().rstrip("=")
    assert empreinte_sha256(CLE_A) == attendu
