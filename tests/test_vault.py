"""Tests de la brique 08 (Verrou) — le coffre est pur, testable sans Qt.

Couvre : activation puis déverrouillage (bon/mauvais mot de passe), round-trip
d'un secret, changement de mot de passe conservant les secrets, désactivation qui
supprime les fichiers, et le comportement documenté du coffre verrouillé
(`get_secret` → None, `set_secret` → lève).
"""
import base64
import json
import os

import pytest
from cryptography.fernet import Fernet

from core.vault import CORRUPT_VAULT, UNLOCKED, WRONG_PASSWORD, Vault, VaultLocked, _scrypt


class _FakeConfig:
    """Config minimale : le coffre ne lit que `config.path` (pour le dossier)."""

    def __init__(self, path):
        self.path = path


def _vault(tmp_path) -> Vault:
    return Vault(_FakeConfig(str(tmp_path / "config.json")))


# --------------------------------------------------------------- activation
def test_enable_cree_les_fichiers_et_deverrouille(tmp_path):
    v = _vault(tmp_path)
    assert v.is_enabled() is False
    v.enable("motdepasse")
    assert v.is_enabled() is True
    assert v.is_unlocked() is True
    assert os.path.exists(str(tmp_path / "vault.meta"))
    assert os.path.exists(str(tmp_path / "vault.enc"))


def test_enable_refuse_mot_de_passe_vide(tmp_path):
    with pytest.raises(ValueError):
        _vault(tmp_path).enable("")


# --------------------------------------------------------------- unlock
def test_unlock_bon_mot_de_passe(tmp_path):
    _vault(tmp_path).enable("secret")
    v2 = _vault(tmp_path)  # nouvelle instance : simule un relancement
    assert v2.is_enabled() is True
    assert v2.is_unlocked() is False
    assert v2.unlock("secret") is True
    assert v2.is_unlocked() is True


def test_unlock_mauvais_mot_de_passe(tmp_path):
    _vault(tmp_path).enable("secret")
    v2 = _vault(tmp_path)
    assert v2.unlock("mauvais") is False
    assert v2.is_unlocked() is False


def test_unlock_detaille_distingue_mot_de_passe_et_coffre_corrompu(tmp_path):
    _vault(tmp_path).enable("secret")
    v2 = _vault(tmp_path)
    assert v2.unlock_detailed("mauvais") == WRONG_PASSWORD
    assert v2.unlock_detailed("secret") == UNLOCKED

    (tmp_path / "vault.enc").write_bytes(b"illisible")
    assert _vault(tmp_path).unlock_detailed("secret") == CORRUPT_VAULT


def test_coffre_partiel_n_est_pas_considere_comme_desactive(tmp_path):
    (tmp_path / "vault.meta").write_text("{}", encoding="utf-8")
    v = _vault(tmp_path)
    assert v.is_enabled() is False
    assert v.storage_state() == "incomplete"
    assert v.unlock_detailed("secret") == CORRUPT_VAULT


def test_lock_referme_sans_desactiver(tmp_path):
    """`lock()` retire la clé de mémoire mais garde le verrou activé (bouton
    « Oublier le mot de passe » des Réglages)."""
    v = _vault(tmp_path)
    v.enable("secret")
    v.set_secret("ssh_password", "hunter2")

    v.lock()
    assert v.is_unlocked() is False
    assert v.is_enabled() is True                 # rien n'est supprimé
    assert v.get_secret("ssh_password") is None   # secret redevenu illisible
    with pytest.raises(VaultLocked):
        v.set_secret("ssh_password", "x")

    assert v.unlock("secret") is True             # re-saisie du mot de passe
    assert v.get_secret("ssh_password") == "hunter2"


# --------------------------------------------------------------- secrets
def test_secret_round_trip_apres_relancement(tmp_path):
    v = _vault(tmp_path)
    v.enable("pw")
    v.set_secret("ssh_password", "hunter2")

    v2 = _vault(tmp_path)
    assert v2.unlock("pw") is True
    assert v2.get_secret("ssh_password") == "hunter2"


def test_get_secret_absent_renvoie_none(tmp_path):
    v = _vault(tmp_path)
    v.enable("pw")
    assert v.get_secret("inexistant") is None


def test_set_secret_vide_efface(tmp_path):
    v = _vault(tmp_path)
    v.enable("pw")
    v.set_secret("ssh_password", "x")
    v.set_secret("ssh_password", "")
    assert v.get_secret("ssh_password") is None


def test_coffre_verrouille_get_none_set_leve(tmp_path):
    _vault(tmp_path).enable("pw")
    v2 = _vault(tmp_path)  # pas encore déverrouillé
    assert v2.get_secret("ssh_password") is None
    with pytest.raises(VaultLocked):
        v2.set_secret("ssh_password", "x")


# --------------------------------------------------------------- change_password
def test_change_password_conserve_les_secrets(tmp_path):
    v = _vault(tmp_path)
    v.enable("ancien")
    v.set_secret("ssh_password", "gardé")

    assert v.change_password("ancien", "nouveau") is True

    v2 = _vault(tmp_path)
    assert v2.unlock("ancien") is False       # l'ancien ne marche plus
    assert v2.unlock("nouveau") is True
    assert v2.get_secret("ssh_password") == "gardé"


def test_change_password_mauvais_ancien(tmp_path):
    v = _vault(tmp_path)
    v.enable("ancien")
    assert v.change_password("faux", "nouveau") is False


# ------------------------------------------------ rétrocompatibilité params
def test_unlock_coffre_ancien_avec_n_plus_faible(tmp_path):
    """Un coffre écrit avec des paramètres scrypt plus faibles (ancien format)
    doit encore s'ouvrir : les params sont relus dans vault.meta, pas figés."""
    old_n, old_r, old_p = 2 ** 14, 8, 1
    key_salt = os.urandom(16)
    verifier_salt = os.urandom(16)
    verifier = _scrypt("ancien-pw", verifier_salt, old_n, old_r, old_p)
    meta = {
        "key_salt": base64.b64encode(key_salt).decode("ascii"),
        "verifier_salt": base64.b64encode(verifier_salt).decode("ascii"),
        "verifier": base64.b64encode(verifier).decode("ascii"),
        "n": old_n, "r": old_r, "p": old_p,
    }
    raw = _scrypt("ancien-pw", key_salt, old_n, old_r, old_p)
    fernet = Fernet(base64.urlsafe_b64encode(raw))
    token = fernet.encrypt(json.dumps({"ssh_password": "legacy"}).encode("utf-8"))
    (tmp_path / "vault.meta").write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / "vault.enc").write_bytes(token)

    v = _vault(tmp_path)
    assert v.unlock("mauvais") is False
    assert v.unlock("ancien-pw") is True
    assert v.get_secret("ssh_password") == "legacy"


def test_enable_stocke_les_params_scrypt(tmp_path):
    _vault(tmp_path).enable("pw")
    meta = json.loads((tmp_path / "vault.meta").read_text(encoding="utf-8"))
    assert {"n", "r", "p"} <= meta.keys()


# --------------------------------------------------------------- disable
def test_disable_supprime_les_fichiers(tmp_path):
    v = _vault(tmp_path)
    v.enable("pw")
    v.set_secret("ssh_password", "x")
    v.disable()
    assert v.is_enabled() is False
    assert v.is_unlocked() is False
    assert not os.path.exists(str(tmp_path / "vault.meta"))
    assert not os.path.exists(str(tmp_path / "vault.enc"))
