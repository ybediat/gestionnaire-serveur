"""Dossier des clés de ce PC : `~/.ssh/gestionnaire_serveur` (27/12/2026).

Aucune vraie clé du PC n'est touchée : tout se passe sous `tmp_path`.
"""

import os

from core.cles_ssh import (
    chemin_cle_libre,
    cle_deja_presente,
    dossier_cles_application,
    dossiers_cles_connus,
    preparer_dossier_cles,
)


def test_dossier_dans_le_ssh_personnel(tmp_path):
    attendu = os.path.join(str(tmp_path), ".ssh", "gestionnaire_serveur")
    assert dossier_cles_application(str(tmp_path)) == attendu


def test_dossiers_connus_le_neuf_d_abord(tmp_path):
    donnees = str(tmp_path / "programme")
    dossiers = dossiers_cles_connus(donnees, str(tmp_path))
    assert dossiers == [
        os.path.join(str(tmp_path), ".ssh", "gestionnaire_serveur"),
        os.path.join(donnees, "cles"),
        os.path.join(str(tmp_path), ".ssh"),
    ]


def test_cle_ancienne_retrouvee_sur_place(tmp_path):
    """Une clé d'avant le 27/12/2026 est réutilisée là où elle est."""
    ancien = tmp_path / ".ssh"
    ancien.mkdir()
    (ancien / "id_gestionnaire").write_text("x")
    neuf = tmp_path / ".ssh" / "gestionnaire_serveur"
    assert cle_deja_presente("id_gestionnaire", [str(neuf), str(ancien)]) == str(
        ancien / "id_gestionnaire")
    assert cle_deja_presente("pgtunnel", [str(neuf), str(ancien)]) == ""


def test_cle_neuve_prioritaire(tmp_path):
    ancien, neuf = tmp_path / "a", tmp_path / "n"
    for d in (ancien, neuf):
        d.mkdir()
        (d / "id_gestionnaire").write_text("x")
    assert cle_deja_presente("id_gestionnaire", [str(neuf), str(ancien)]) == str(
        neuf / "id_gestionnaire")


def test_nom_libre_ne_vise_jamais_une_paire_existante(tmp_path):
    assert chemin_cle_libre(str(tmp_path), "id_gestionnaire") == str(tmp_path / "id_gestionnaire")
    (tmp_path / "id_gestionnaire").write_text("x")
    assert chemin_cle_libre(str(tmp_path), "id_gestionnaire") == str(tmp_path / "id_gestionnaire_2")
    # Un `.pub` orphelin compte aussi : on ne l'écraserait pas davantage.
    (tmp_path / "id_gestionnaire_2.pub").write_text("x")
    assert chemin_cle_libre(str(tmp_path), "id_gestionnaire") == str(tmp_path / "id_gestionnaire_3")


def test_preparer_cree_le_dossier(tmp_path):
    dossier = str(tmp_path / ".ssh" / "gestionnaire_serveur")
    assert preparer_dossier_cles(dossier) == dossier
    assert os.path.isdir(dossier)
    if os.name != "nt":
        assert os.stat(dossier).st_mode & 0o777 == 0o700
        assert os.stat(os.path.dirname(dossier)).st_mode & 0o777 == 0o700
    # Deux fois de suite : rien ne casse.
    assert preparer_dossier_cles(dossier) == dossier
