"""Fichier d'incidents de `dev_hook` : en-tête seul = rien à signaler.

Le fil de garde de faulthandler lui-même n'est pas testé ici (il remplacerait
celui de pytest) : on teste la préparation du fichier, logique pure.
"""
import os

from dev_hook import preparer_fichier_incidents


def test_premier_lancement_cree_l_en_tete(tmp_path):
    chemin = str(tmp_path / "incidents-interface.log")
    assert preparer_fichier_incidents(chemin, "28/11/2026 14:00:00") is False
    with open(chemin, encoding="utf-8") as f:
        assert f.read() == "Session ouverte le 28/11/2026 14:00:00\n"
    assert not os.path.exists(chemin + ".precedent")


def test_session_sans_incident_rien_a_signaler(tmp_path):
    chemin = str(tmp_path / "incidents-interface.log")
    preparer_fichier_incidents(chemin, "27/11/2026 09:00:00")
    assert preparer_fichier_incidents(chemin, "28/11/2026 14:00:00") is False
    assert not os.path.exists(chemin + ".precedent")


def test_incident_precedent_conserve_et_signale(tmp_path):
    chemin = str(tmp_path / "incidents-interface.log")
    preparer_fichier_incidents(chemin, "27/11/2026 09:00:00")
    with open(chemin, "a", encoding="utf-8") as f:
        f.write("Timeout (0:00:15)!\nThread 0x0001 (most recent call first):\n")
    assert preparer_fichier_incidents(chemin, "28/11/2026 14:00:00") is True
    with open(chemin + ".precedent", encoding="utf-8") as f:
        assert "Timeout (0:00:15)!" in f.read()
    with open(chemin, encoding="utf-8") as f:
        assert f.read() == "Session ouverte le 28/11/2026 14:00:00\n"


def test_dossier_inaccessible_ne_leve_pas(tmp_path):
    chemin = str(tmp_path / "absent" / "incidents-interface.log")
    assert preparer_fichier_incidents(chemin, "28/11/2026 14:00:00") is False
