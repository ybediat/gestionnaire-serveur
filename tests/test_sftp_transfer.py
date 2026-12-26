"""Contrat des transferts SFTP utilisés par sauvegarde et restauration."""
from __future__ import annotations

import hashlib
import io
import time

from PySide6.QtWidgets import QApplication

import pytest

from core.ssh import FakeSshService, SshService, TransferHandle, _FichierHachant, _TransferCancelled


def _attendre(condition, timeout=2.0):
    limite = time.monotonic() + timeout
    app = QApplication.instance()
    while not condition() and time.monotonic() < limite:
        app.processEvents()
        time.sleep(0.01)
    assert condition()


def test_api_get_put_identique_sur_les_deux_services():
    for service in (SshService, FakeSshService):
        assert hasattr(service, "sftp_get")
        assert hasattr(service, "sftp_put")


def test_handle_annulation_idempotent():
    handle = TransferHandle()
    assert not handle.is_cancelled()
    handle.cancel()
    handle.cancel()
    assert handle.is_cancelled()


def test_fake_put_progresse_et_termine(tmp_path):
    local = tmp_path / "sauvegarde.dump"
    local.write_bytes(b"x" * 1000)
    progression = []
    fini = []
    service = FakeSshService()
    handle = service.sftp_put(
        str(local), "/tmp/sauvegarde.dump",
        lambda fait, total: progression.append((fait, total)),
        lambda ok, message: fini.append((ok, message)),
    )
    assert isinstance(handle, TransferHandle)
    _attendre(lambda: bool(fini))
    assert fini == [(True, "")]
    assert progression and progression[-1] == (1000, 1000)


def test_fake_put_est_reellement_annulable(tmp_path):
    local = tmp_path / "sauvegarde.dump"
    local.write_bytes(b"x" * 1000)
    fini = []
    service = FakeSshService()
    handle = service.sftp_put(
        str(local), "/tmp/sauvegarde.dump", None,
        lambda ok, message: fini.append((ok, message)),
    )
    handle.cancel()
    _attendre(lambda: bool(fini))
    assert fini == [(False, "transfert annulé")]


def test_fichier_hachant_accumule_la_meme_empreinte_quen_relisant():
    # L'empreinte accumulée bloc par bloc pendant la lecture (comme pendant un
    # putfo réel) doit être identique à un sha256 direct du contenu — c'est ce
    # qui permet de ne plus relire le fichier local une seconde fois après
    # l'envoi (core/ssh.py::sftp_put).
    contenu = b"contenu de sauvegarde" * 5000
    empreinte = hashlib.sha256()
    lecteur = _FichierHachant(io.BytesIO(contenu), empreinte, TransferHandle())
    relu = b""
    while True:
        bloc = lecteur.read(1024)
        if not bloc:
            break
        relu += bloc
    assert relu == contenu
    assert empreinte.hexdigest() == hashlib.sha256(contenu).hexdigest()


def test_fichier_hachant_respecte_lannulation():
    handle = TransferHandle()
    lecteur = _FichierHachant(io.BytesIO(b"x" * 100), hashlib.sha256(), handle)
    handle.cancel()
    with pytest.raises(_TransferCancelled):
        lecteur.read(10)


def test_fake_get_necrase_pas_la_cible_avant_la_fin(tmp_path):
    local = tmp_path / "sauvegarde.dump"
    local.write_bytes(b"ancienne")
    fini = []
    service = FakeSshService()
    handle = service.sftp_get(
        "/tmp/source.dump", str(local), None,
        lambda ok, message: fini.append((ok, message)),
    )
    handle.cancel()
    _attendre(lambda: bool(fini))
    assert local.read_bytes() == b"ancienne"
    assert not (tmp_path / "sauvegarde.dump.part").exists()
