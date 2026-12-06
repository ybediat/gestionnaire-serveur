"""Tests de `core.ssh._message_echec_connexion` — traduction des échecs de
connexion en messages clairs (brique corrective du 20/08/2026 : une VM
éteinte remontait une trace paramiko brute en anglais)."""
import socket

import paramiko
import pytest

from core.ssh import CleHoteChangee, _message_echec_connexion, est_echec_auth


def test_cle_hote_changee_passe_inchangee():
    exc = CleHoteChangee("192.168.1.94:2222", "La clé d'hôte de 192.168.1.94:2222 a CHANGÉ…")
    assert _message_echec_connexion(exc) == str(exc)


def test_timeout_maison_passe_inchange():
    exc = TimeoutError("Connexion SSH expirée après 20 s")
    assert _message_echec_connexion(exc) == "Connexion SSH expirée après 20 s"


def test_authentification_refusee():
    exc = paramiko.AuthenticationException("Authentication failed.")
    assert "Authentification refusée" in _message_echec_connexion(exc)


@pytest.mark.parametrize("exc", [
    EOFError(),
    paramiko.SSHException("Error reading SSH protocol banner" + str(EOFError())),
])
def test_banniere_ssh_absente_signale_serveur_eteint(exc):
    message = _message_echec_connexion(exc)
    assert "éteint" in message
    assert "SSH" in message


def test_connexion_refusee():
    exc = ConnectionRefusedError("[Errno 111] Connection refused")
    assert "Connexion refusée" in _message_echec_connexion(exc)


def test_pas_de_route_vers_hote():
    exc = OSError("[Errno 113] No route to host")
    assert "injoignable" in _message_echec_connexion(exc)


def test_timeout_generique():
    exc = socket.timeout("timed out")
    assert "Délai dépassé" in _message_echec_connexion(exc)


def test_message_inconnu_passe_tel_quel():
    exc = ValueError("un message tout à fait inhabituel")
    assert _message_echec_connexion(exc) == str(exc)


# --- est_echec_auth : distingue « identifiants refusés » d'un serveur injoignable.
#     `main_window` s'en sert pour oublier le mot de passe SSH mémorisé plutôt
#     que de le resservir en boucle après un refus (réinstallation d'un serveur
#     de test avec un nouveau mot de passe).

def test_est_echec_auth_vrai_pour_authentication_exception():
    assert est_echec_auth(paramiko.AuthenticationException("Authentication failed.")) is True


@pytest.mark.parametrize("exc", [
    ConnectionRefusedError("[Errno 111] Connection refused"),
    socket.timeout("timed out"),
    OSError("[Errno 113] No route to host"),
    CleHoteChangee("h:22", "clé changée"),
    EOFError(),
])
def test_est_echec_auth_faux_pour_les_autres_echecs(exc):
    assert est_echec_auth(exc) is False
