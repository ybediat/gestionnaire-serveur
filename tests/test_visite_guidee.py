"""Tests brique 61 — visite guidée illustrée.

`Diapositive`/`DIAPOSITIVES` : données pures. `chemin_ressource` (côté
core/fichiers_proteges.py) : motif dev/compilé PORTABLE, jumeau de
`dossier_donnees` — voir `tests/test_fichiers_proteges.py` pour la détection
Nuitka elle-même. Pas de test de widget Qt (`TutorielDialog`), par convention
du projet.
"""
import os
import sys

from core.fichiers_proteges import chemin_ressource
from ui.visite_guidee import DIAPOSITIVES


def test_diapositives_non_vide():
    assert DIAPOSITIVES


def test_diapositives_titre_et_texte_non_vides():
    for diapo in DIAPOSITIVES:
        assert diapo.titre.strip()
        assert diapo.texte.strip()


def test_chemin_ressource_non_gele():
    attendu = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "assets", "visite_guidee", "dashboard.png",
    )
    assert chemin_ressource("assets", "visite_guidee", "dashboard.png") == attendu


def test_chemin_ressource_compile_nuitka(monkeypatch, tmp_path):
    """Mode portable : compilé, la ressource se cherche à côté de l'exe."""
    exe = tmp_path / "GestionnaireServeur.exe"
    monkeypatch.setattr(sys.modules["__main__"], "__compiled__", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert chemin_ressource("assets", "img.png") == os.path.join(str(tmp_path), "assets", "img.png")
