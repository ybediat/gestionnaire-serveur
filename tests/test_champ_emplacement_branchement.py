"""Le champ d'emplacement ne doit plus réagir à la connexion une fois détruit.

Cas réel du 27/12/2026 : après la fermeture des Réglages, chaque changement
de connexion (arrêt du serveur, reconnexions) levait « Internal C++ object
(QPushButton) already deleted » : le champ était branché sur le signal du
service SSH, qui vit plus longtemps que lui, par un lambda que Qt ne savait
pas couper. Pas un test d'affichage : seulement la durée du branchement.
"""
import sys

import pytest

pytest.importorskip("PySide6")

import shiboken6  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from core.ssh import FakeSshService  # noqa: E402
from ui.champ_emplacement import ChampEmplacement  # noqa: E402

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def erreurs(monkeypatch):
    """Les exceptions levées dans un slot Qt passent par sys.excepthook."""
    vues = []
    monkeypatch.setattr(sys, "excepthook", lambda *infos: vues.append(infos[1]))
    return vues


def test_champ_vivant_suit_la_connexion(erreurs):
    ssh = FakeSshService(None)
    champ = ChampEmplacement("/srv", None, usage="stacks", ssh=ssh)
    assert not champ._bouton.isEnabled()
    ssh.connect_to("serveur", 22, "demo")
    assert champ._bouton.isEnabled()
    ssh.disconnect()
    assert not champ._bouton.isEnabled()
    assert erreurs == []
    shiboken6.delete(champ)


def test_champ_detruit_puis_connexion_qui_change(erreurs):
    ssh = FakeSshService(None)
    champ = ChampEmplacement("/srv", None, usage="stacks", ssh=ssh)
    shiboken6.delete(champ)
    for etat in ("déconnecté", "connexion", "erreur: hôte injoignable", "connecté"):
        ssh.state_changed.emit(etat)
    assert erreurs == []


def test_dialogue_ferme_puis_connexion_qui_change(erreurs):
    """Chemin réel : le champ vit dans un dialogue détruit après sa fermeture."""
    ssh = FakeSshService(None)
    dialogue = QDialog()
    ChampEmplacement("/srv", dialogue, usage="stacks", ssh=ssh)
    dialogue.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not shiboken6.isValid(dialogue)
    ssh.state_changed.emit("déconnecté")
    assert erreurs == []
