"""Relecture sécurité (F3) : le hash Argon2 d'Authelia est calculé sur le PC."""

import base64

import pytest

from core import authelia


def _b64(texte: str) -> bytes:
    return base64.b64decode(texte + "=" * (-len(texte) % 4))


def test_hash_local_format_phc_lu_par_authelia():
    h = authelia.hash_argon2_local("Mot de passe é!")
    if h is None:
        pytest.skip("cryptography sans Argon2id")
    # Même forme que la sortie de `authelia crypto hash generate argon2`.
    assert h.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert authelia._RE_HASH.fullmatch(h)
    _, _, _, _, sel, cle = h.split("$")
    assert len(_b64(sel)) == 16 and len(_b64(cle)) == 32


def test_hash_local_verifiable_et_sel_aleatoire():
    h1 = authelia.hash_argon2_local("secret")
    if h1 is None:
        pytest.skip("cryptography sans Argon2id")
    h2 = authelia.hash_argon2_local("secret")
    assert h1 != h2  # sel tiré à chaque fois
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    _, _, _, _, sel, cle = h1.split("$")
    Argon2id(salt=_b64(sel), length=32, iterations=3, lanes=4,
             memory_cost=65536).verify(b"secret", _b64(cle))
