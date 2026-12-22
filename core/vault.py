"""core/vault.py — verrou de l'application + coffre de secrets (brique 08).

L'appli donne un accès root au serveur : on veut pouvoir la verrouiller par un
mot de passe maître OPTIONNEL, activable après coup sans rien casser. Le même
coffre permet enfin de mémoriser le mot de passe SSH entre deux sessions (chiffré,
jamais en clair sur le disque).

Cryptographie (sans rien inventer) :
  * dérivation : `scrypt` (sel aléatoire) → 32 octets → clé **Fernet** ;
  * vérificateur du mot de passe : un `scrypt` SÉPARÉ (son propre sel), jamais la
    clé de chiffrement ni son hash — connaître le vérificateur ne révèle pas la clé ;
  * secrets : dict JSON chiffré par Fernet (AES-128-CBC + HMAC, horodaté).

Les paramètres scrypt (n, r, p) sont ÉCRITS dans `vault.meta` et RELUS au
déverrouillage : on peut donc durcir les défauts (voir `_SCRYPT_N`) sans rendre
illisibles les coffres déjà créés — ils continuent d'ouvrir avec leurs propres
paramètres. Un coffre est « remis à niveau » lors d'un changement de mot de passe.

Deux fichiers, à côté de `config.json` :
  * `vault.meta` — sels + params scrypt + vérificateur (aucun secret) ;
  * `vault.enc`  — les secrets chiffrés.

Écriture atomique : chaque fichier est écrit dans un `.tmp` (fsync) puis basculé
par `os.replace` (atomique sous Windows comme POSIX) — un crash en pleine écriture
ne laisse jamais un fichier tronqué. `change_password` réécrit d'abord les secrets
(nouvelle clé) puis la meta : le coffre n'est jamais vidé sur le disque. Reste une
fenêtre de deux `os.replace` consécutifs où meta et enc pourraient se désaccorder ;
elle est de l'ordre de la microseconde et sans perte de secret en mémoire.

État en mémoire : la clé Fernet dérivée n'est détenue qu'après `enable`/`unlock`
et disparaît à la fermeture du process. `is_unlocked()` dit si elle est présente.

Secrets PAR SERVEUR (brique 16) : les clés sont préfixées en interne par le
profil actif (`srv:<id>:<cle>`). Les appelants gardent leur clé nue
(`ssh_password`, `disk_passphrase`, `pg_password:<id>`, `console_history`) et
deviennent « par serveur » sans changer une ligne — l'historique de la console
suit lui aussi le serveur, ce qui est le comportement voulu. Un profil issu d'un
`config.json` version 1 porte le marqueur `secrets_v1` : au premier
déverrouillage, ses clés nues sont renommées en clés préfixées (idempotent).

Contrat testé (`tests/test_vault.py`) :
  * `get_secret` sur coffre verrouillé ou clé absente → **None** ;
  * `set_secret` sur coffre verrouillé → **lève** `VaultLocked`.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import tempfile

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from core.profils import prefixe_secrets, secret_key

# Clés nues connues, migrées vers leur forme préfixée au premier déverrouillage
# d'un profil issu d'un config.json version 1 (voir `_migrer_secrets_v1`).
_CLES_V1 = ("ssh_password", "disk_passphrase", "console_history")
_PREFIXES_V1 = ("pg_password:",)

# Paramètres scrypt par DÉFAUT, appliqués aux coffres nouvellement créés
# (`enable`). Les coffres existants gardent les paramètres stockés dans leur
# `vault.meta` : monter ces valeurs ne casse rien. N=2**17 suit la reco OWASP
# 2024 pour scrypt (~0,5 s / ~128 Mo par dérivation, une fois au déverrouillage).
_SCRYPT_N = 2 ** 17
_SCRYPT_R = 8
_SCRYPT_P = 1
_KEY_LEN = 32
_SALT_LEN = 16

# Résultats détaillés du déverrouillage. ``unlock()`` conserve son ancien
# contrat booléen ; l'interface de démarrage utilise ces valeurs pour ne pas
# présenter un coffre endommagé comme un simple mot de passe incorrect.
UNLOCKED = "unlocked"
WRONG_PASSWORD = "wrong_password"
CORRUPT_VAULT = "corrupt_vault"


class VaultLocked(RuntimeError):
    """Levée quand une opération exige un coffre déverrouillé (ex. set_secret)."""


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    """Dérive 32 octets d'un mot de passe et d'un sel (scrypt, params explicites)."""
    kdf = Scrypt(salt=salt, length=_KEY_LEN, n=n, r=r, p=p)
    return kdf.derive(password.encode("utf-8"))


def _atomic_write(path: str, data: bytes) -> None:
    """Écrit `data` dans `path` de façon atomique (tmp + fsync + os.replace).

    Le fichier temporaire est créé dans le même dossier que la cible pour que
    `os.replace` reste un simple renommage atomique (même système de fichiers).
    """
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".vault-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


class Vault:
    """Coffre chiffré + verrou maître. Fichiers déduits du dossier de config.json."""

    def __init__(self, config):
        directory = os.path.dirname(os.path.abspath(config.path))
        self._config = config
        self._meta_path = os.path.join(directory, "vault.meta")
        self._enc_path = os.path.join(directory, "vault.enc")
        self._fernet: Fernet | None = None       # présent = déverrouillé
        self._secrets: dict[str, str] = {}

    # ------------------------------------------------------------------ état
    def is_enabled(self) -> bool:
        """Le verrou est-il configuré ? (les deux fichiers existent)."""
        return os.path.exists(self._meta_path) and os.path.exists(self._enc_path)

    def storage_state(self) -> str:
        """Retourne ``disabled``, ``ready`` ou ``incomplete``.

        Un seul des deux fichiers ne signifie jamais que le verrou a été
        désactivé proprement. Ce cas doit être signalé au lancement plutôt que
        d'ouvrir silencieusement l'application sans ses secrets.
        """
        meta = os.path.exists(self._meta_path)
        enc = os.path.exists(self._enc_path)
        if meta and enc:
            return "ready"
        if meta or enc:
            return "incomplete"
        return "disabled"

    def is_unlocked(self) -> bool:
        """La clé de chiffrement est-elle en mémoire (coffre ouvert) ?"""
        return self._fernet is not None

    # --------------------------------------------------------- activation
    def enable(self, password: str) -> None:
        """Crée le verrou : sels + vérificateur + coffre vide, puis déverrouille."""
        if not password:
            raise ValueError("mot de passe maître vide")
        meta, fernet = self._forge(password)
        self._write_meta(meta)
        self._fernet = fernet
        self._secrets = {}
        self._write_secrets()

    def disable(self) -> None:
        """Supprime le verrou et tous les secrets (fichiers effacés)."""
        for path in (self._enc_path, self._meta_path):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        self._fernet = None
        self._secrets = {}

    def lock(self) -> None:
        """Oublie la clé de chiffrement (coffre refermé) sans supprimer de fichier.

        Le verrou reste ACTIVÉ : `is_enabled()` reste vrai, `is_unlocked()`
        repasse à faux, les secrets redeviennent illisibles jusqu'au prochain
        `unlock()`. Sert au bouton « Oublier le mot de passe » des Réglages —
        avant, il fallait désactiver le verrou puis relancer l'application.
        """
        self._fernet = None
        self._secrets = {}

    def unlock(self, password: str) -> bool:
        """Déverrouille avec le mot de passe. False si mauvais (rien n'est ouvert)."""
        return self.unlock_detailed(password) == UNLOCKED

    def unlock_detailed(self, password: str) -> str:
        """Déverrouille et distingue mot de passe faux et coffre endommagé."""
        if self.storage_state() != "ready":
            return CORRUPT_VAULT
        meta = self._read_meta()
        if meta is None:
            return CORRUPT_VAULT
        try:
            verifier_salt = base64.b64decode(meta["verifier_salt"], validate=True)
            expected = base64.b64decode(meta["verifier"], validate=True)
            key_salt = base64.b64decode(meta["key_salt"], validate=True)
        except (KeyError, TypeError, ValueError, binascii.Error):
            return CORRUPT_VAULT
        if (len(verifier_salt) != _SALT_LEN or len(key_salt) != _SALT_LEN
                or len(expected) != _KEY_LEN):
            return CORRUPT_VAULT
        # Paramètres scrypt PROPRES à ce coffre (avec repli sur les défauts si un
        # champ manque) : indispensable pour ouvrir un coffre créé avec un N moindre.
        n, r, p = self._params(meta)
        # Les paramètres viennent d'un fichier local modifiable. Les borner évite
        # qu'une meta corrompue réserve une quantité de mémoire démesurée.
        if (n < 2 ** 10 or n > 2 ** 20 or n & (n - 1)
                or r < 1 or r > 32 or p < 1 or p > 16):
            return CORRUPT_VAULT
        try:
            candidate = _scrypt(password, verifier_salt, n, r, p)
        except (MemoryError, OverflowError, TypeError, ValueError):
            return CORRUPT_VAULT
        if not hmac.compare_digest(candidate, expected):
            return WRONG_PASSWORD
        try:
            fernet = self._fernet_from(password, key_salt, n, r, p)
        except (MemoryError, OverflowError, TypeError, ValueError):
            return CORRUPT_VAULT
        secrets = self._read_secrets(fernet)
        if secrets is None:
            return CORRUPT_VAULT
        self._fernet = fernet
        self._secrets = secrets
        self._migrer_secrets_v1()   # clés nues → clés par profil (brique 16)
        return UNLOCKED

    def change_password(self, old: str, new: str) -> bool:
        """Change le mot de passe en conservant les secrets. False si `old` faux.

        Remet aussi le coffre aux paramètres scrypt courants. Écrit les secrets
        (nouvelle clé) AVANT la meta pour ne jamais laisser un coffre vidé.
        """
        if not new:
            raise ValueError("nouveau mot de passe vide")
        if not self.unlock(old):
            return False
        secrets = dict(self._secrets)
        meta, fernet = self._forge(new)   # nouveaux sels/vérificateur/clé
        self._fernet = fernet
        self._secrets = secrets
        self._write_secrets()             # enc ré-chiffré avec la nouvelle clé
        self._write_meta(meta)            # puis la meta correspondante
        return True

    # ---------------------------------------------------------- secrets
    def get_secret(self, key: str) -> str | None:
        """Valeur d'un secret. None si coffre verrouillé ou clé absente/vide."""
        if self._fernet is None:
            return None
        value = self._secrets.get(self._cle(key))
        return value or None

    def set_secret(self, key: str, value: str) -> None:
        """Stocke (ou efface si `value` vide) un secret. Lève si coffre verrouillé."""
        if self._fernet is None:
            raise VaultLocked("coffre verrouillé : impossible d'écrire un secret")
        cle = self._cle(key)
        if value:
            self._secrets[cle] = value
        else:
            self._secrets.pop(cle, None)
        self._write_secrets()

    def purger_profil(self, profil_id: str) -> None:
        """Efface TOUS les secrets d'un profil (suppression d'un serveur).

        Sans effet si le coffre est verrouillé : les secrets restent chiffrés,
        inaccessibles, et seront purgés au prochain passage si besoin.
        """
        if self._fernet is None:
            return
        prefixe = prefixe_secrets(profil_id)
        avant = len(self._secrets)
        self._secrets = {k: v for k, v in self._secrets.items() if not k.startswith(prefixe)}
        if len(self._secrets) != avant:
            self._write_secrets()

    # ------------------------------------------------- namespacing par profil
    def _profil_id(self) -> str:
        """Id du profil actif, ou "" si la config n'en gère pas (tests, socle nu)."""
        lecteur = getattr(self._config, "profil_actif_id", None)
        if not callable(lecteur):
            return ""
        try:
            return lecteur() or ""
        except Exception:  # noqa: BLE001 — un coffre ne doit jamais planter là-dessus
            return ""

    def _cle(self, key: str) -> str:
        """Clé réelle en base : préfixée par le profil actif quand il y en a un."""
        profil_id = self._profil_id()
        return secret_key(profil_id, key) if profil_id or key.startswith("global:") else key

    def _migrer_secrets_v1(self) -> None:
        """Renomme les clés nues du profil actif en clés préfixées (idempotent).

        Déclenché après un déverrouillage réussi quand le profil porte le
        marqueur `secrets_v1` (config.json migré depuis la version 1).
        """
        config = self._config
        marqueur = getattr(config, "profil_actif_secrets_v1", None)
        if not callable(marqueur) or not marqueur():
            return
        profil_id = self._profil_id()
        if not profil_id:
            return
        change = False
        for cle in list(self._secrets):
            if cle.startswith("srv:"):
                continue  # déjà préfixée
            connue = cle in _CLES_V1 or any(cle.startswith(p) for p in _PREFIXES_V1)
            if not connue:
                continue
            self._secrets[secret_key(profil_id, cle)] = self._secrets.pop(cle)
            change = True
        if change:
            self._write_secrets()
        effacer = getattr(config, "effacer_marqueur_secrets_v1", None)
        if callable(effacer):
            effacer()

    # ------------------------------------------------------------ interne
    @staticmethod
    def _params(meta: dict) -> tuple[int, int, int]:
        """Paramètres scrypt du coffre, avec repli sur les défauts du module."""
        try:
            return (
                int(meta.get("n", _SCRYPT_N)),
                int(meta.get("r", _SCRYPT_R)),
                int(meta.get("p", _SCRYPT_P)),
            )
        except (TypeError, ValueError):
            return (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P)

    @staticmethod
    def _forge(password: str) -> tuple[dict, Fernet]:
        """Fabrique une meta neuve (sels + vérificateur + params) et sa clé Fernet."""
        key_salt = os.urandom(_SALT_LEN)
        verifier_salt = os.urandom(_SALT_LEN)
        verifier = _scrypt(password, verifier_salt, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
        meta = {
            "key_salt": base64.b64encode(key_salt).decode("ascii"),
            "verifier_salt": base64.b64encode(verifier_salt).decode("ascii"),
            "verifier": base64.b64encode(verifier).decode("ascii"),
            "n": _SCRYPT_N,
            "r": _SCRYPT_R,
            "p": _SCRYPT_P,
        }
        fernet = Vault._fernet_from(password, key_salt, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
        return meta, fernet

    @staticmethod
    def _fernet_from(password: str, key_salt: bytes, n: int, r: int, p: int) -> Fernet:
        raw = _scrypt(password, key_salt, n, r, p)
        return Fernet(base64.urlsafe_b64encode(raw))

    def _write_meta(self, meta: dict) -> None:
        _atomic_write(self._meta_path, json.dumps(meta, indent=2).encode("utf-8"))

    def _read_meta(self) -> dict | None:
        try:
            with open(self._meta_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _write_secrets(self) -> None:
        assert self._fernet is not None
        blob = json.dumps(self._secrets).encode("utf-8")
        token = self._fernet.encrypt(blob)
        _atomic_write(self._enc_path, token)

    def _read_secrets(self, fernet: Fernet) -> dict[str, str] | None:
        try:
            with open(self._enc_path, "rb") as fh:
                token = fh.read()
        except OSError:
            return None
        try:
            blob = fernet.decrypt(token)
            data = json.loads(blob.decode("utf-8"))
        except (InvalidToken, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        return {str(k): str(v) for k, v in data.items()}
