"""tests/test_known_hosts.py — magasin TOFU du SSH normal (`core.ssh._KnownHostsStore`).

Pur, sans Qt : la classe ne dépend d'aucun widget. Couvre le changement
introduit le 19/08/2026 — la clé changée lève désormais `CleHoteChangee`
(sous-classe de `paramiko.SSHException`, donc rien ne casse côté appelants
qui attrapaient encore le type générique) et peut être « oubliée » sur
confirmation explicite de l'utilisateur, pour permettre une reconnexion sans
éditer le fichier JSON à la main.

Couvre aussi le bug du 20/08/2026 : une VM ajoutée sur la même IP que le
vrai serveur, sur un autre port, se voyait refuser la connexion — `_TofuPolicy`
indexait par le seul host, donc la clé de la VM était comparée à celle
mémorisée pour le port 22 du vrai serveur. `_TofuPolicy` indexe désormais par
`host:port`.
"""
import os

import paramiko
import pytest

from core.ssh import CleHoteChangee, _KnownHostsStore, _TofuPolicy


class _CleFactice:
    def __init__(self, keytype: str, fingerprint: str):
        self._keytype = keytype
        self._fingerprint = fingerprint

    def get_name(self) -> str:
        return self._keytype

    def get_base64(self) -> str:
        return self._fingerprint


def _magasin(tmp_path) -> _KnownHostsStore:
    return _KnownHostsStore(path=os.path.join(tmp_path, "known_hosts.json"))


def test_premiere_rencontre_accepte_et_memorise(tmp_path):
    store = _magasin(tmp_path)
    cle = _CleFactice("ssh-ed25519", "AAAA1")
    store.verify_or_add("serveur.local", cle)  # ne lève rien
    store.verify_or_add("serveur.local", cle)  # rejouée : toujours acceptée


def test_cle_changee_leve_clehotechangee_avec_le_bon_hostname(tmp_path):
    store = _magasin(tmp_path)
    store.verify_or_add("serveur.local", _CleFactice("ssh-ed25519", "AAAA1"))
    with pytest.raises(CleHoteChangee) as exc_info:
        store.verify_or_add("serveur.local", _CleFactice("ssh-ed25519", "AAAA2"))
    assert exc_info.value.hostname == "serveur.local"


def test_clehotechangee_est_une_sshexception(tmp_path):
    """Les appelants qui attrapaient encore `paramiko.SSHException` marchent toujours."""
    store = _magasin(tmp_path)
    store.verify_or_add("serveur.local", _CleFactice("ssh-ed25519", "AAAA1"))
    with pytest.raises(paramiko.SSHException):
        store.verify_or_add("serveur.local", _CleFactice("ssh-ed25519", "AAAA2"))


def test_oublier_permet_une_nouvelle_cle(tmp_path):
    store = _magasin(tmp_path)
    store.verify_or_add("serveur.local", _CleFactice("ssh-ed25519", "AAAA1"))
    store.oublier("serveur.local")
    # Reconnue comme une première rencontre : plus aucune exception.
    store.verify_or_add("serveur.local", _CleFactice("ssh-ed25519", "AAAA2"))


def test_oublier_un_hote_inconnu_ne_leve_rien(tmp_path):
    _magasin(tmp_path).oublier("jamais-vu.local")


def test_oublier_ne_touche_pas_les_autres_hotes(tmp_path):
    store = _magasin(tmp_path)
    store.verify_or_add("a.local", _CleFactice("ssh-ed25519", "AAAA1"))
    store.verify_or_add("b.local", _CleFactice("ssh-ed25519", "BBBB1"))
    store.oublier("a.local")
    with pytest.raises(CleHoteChangee):
        store.verify_or_add("b.local", _CleFactice("ssh-ed25519", "BBBB2"))


def test_tofu_policy_indexe_par_host_et_port(tmp_path):
    """Une VM sur la même IP que le vrai serveur, mais un autre port, ne doit
    pas être vue comme une clé d'hôte changée pour ce serveur (bug du
    20/08/2026)."""
    store = _magasin(tmp_path)
    policy_22 = _TofuPolicy(store, 22)
    policy_2222 = _TofuPolicy(store, 2222)

    policy_22.missing_host_key(None, "192.168.1.94", _CleFactice("ssh-ed25519", "SERVEUR"))
    # Même IP, autre port : accepté comme une première rencontre, pas comme
    # un changement de clé du serveur déjà connu.
    policy_2222.missing_host_key(None, "192.168.1.94", _CleFactice("ssh-ed25519", "VM"))

    # Le serveur réel garde sa propre entrée, inchangée.
    with pytest.raises(CleHoteChangee):
        policy_22.missing_host_key(None, "192.168.1.94", _CleFactice("ssh-ed25519", "AUTRE"))
