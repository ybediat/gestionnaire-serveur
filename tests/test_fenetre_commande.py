"""Fenêtre de confirmation : sa taille suit la commande, et rien n'est caché."""
import pytest
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton

from common_styles import COLORS, appliquer_theme_application
from ui.helpers import (
    _CommandDialog,
    _DetailDialog,
    libelle_confirmation,
    libelle_renoncement,
    note_sans_commande,
    separer_description,
)


@pytest.fixture(params=[False, True], ids=["nu", "theme"])
def habillage(request, qapp):
    """Sans puis avec le thème de l'appli : il change polices et marges."""
    style, police = qapp.styleSheet(), qapp.font()
    if request.param:
        appliquer_theme_application(qapp)
    yield
    qapp.setStyleSheet(style)
    qapp.setFont(police)


def _dialogue(commande, titre="Mettre à jour", description="Lancer ?", danger=False):
    return _CommandDialog(None, titre, description, commande, danger)


def test_commande_courte_petite_fenetre_et_script_plafonne(qapp, habillage):
    courte = _dialogue("sudo apt-get update")
    longue = _dialogue("\n".join(f"echo {i}" for i in range(200)))
    assert courte.height() < 260 and courte.width() <= 480
    assert courte.height() < longue.height() <= 560
    assert "200 lignes" in longue._info.text()


@pytest.mark.parametrize("commande", [
    "sudo apt-get update",
    "sudo sh -c '" + "docker compose pull && " * 30 + "true'",
    "un\ndeux\ntrois\nquatre",
    "un\n\n\tdeux\n",
])
def test_commande_exacte_et_entierement_visible(qapp, habillage, commande):
    dialogue = _dialogue(commande)
    dialogue.show()
    qapp.processEvents()
    assert dialogue._view.toPlainText() == commande
    assert dialogue._view.verticalScrollBar().maximum() == 0
    assert dialogue._view.horizontalScrollBar().maximum() == 0
    dialogue.close()


@pytest.mark.parametrize("commande", ["", "  \n", "# action locale (sur ce PC)"])
def test_sans_commande_pas_de_zone_vide(qapp, commande):
    assert _dialogue(commande).findChild(QPlainTextEdit) is None


@pytest.mark.parametrize("commande", [
    "# commentaire\ndocker ps", "#!/bin/sh", "(crontab -l) | crontab -", "Ctrl-C",
    "\u00a0# pas un commentaire pour le shell",
])
def test_une_vraie_commande_reste_toujours_affichee(commande):
    assert note_sans_commande(commande) is None


def test_note_locale_lisible():
    assert note_sans_commande("# action locale") == "Action locale"


@pytest.mark.parametrize("titre, attendu", [
    ("Supprimer le volume", "Supprimer le volume"),
    ("SUPPRIMER\u00a0le volume", "SUPPRIMER le volume"),
    ("Supprimer les versions d'une application", "Supprimer"),
    ("Mettre à jour le système et tous ses paquets", "Confirmer"),
    ("Fichier de sauvegarde raté", "Confirmer"),
    ("", "Confirmer"),
])
def test_libelle_du_bouton(titre, attendu):
    assert libelle_confirmation(titre) == attendu


def test_action_dangereuse_annuler_par_defaut(qapp):
    dialogue = _dialogue("docker rm x", titre="Supprimer le conteneur", danger=True)
    defaut = [b.text() for b in dialogue.findChildren(QPushButton) if b.isDefault()]
    assert defaut == ["Annuler"]


def test_description_rien_ne_se_perd():
    assert separer_description("Lancer ?\n\nDétail.") == ("Lancer ?", "Détail.")
    longue = "Supprimer /srv/a.b v1.2 ? " + "Mot " * 40 + "\n\nFin."
    tete, suite = separer_description(longue)
    assert tete == "Supprimer /srv/a.b v1.2 ?"
    assert (tete + " " + suite).split() == longue.split()


def test_erreur_du_serveur_aussi_ajustee(qapp, habillage):
    court = _DetailDialog(None, "Échec", "Échec", "ligne 1\nligne 2")
    long = _DetailDialog(None, "Échec", "Échec", "ligne\n" * 100)
    assert court.height() < 260 < long.height() <= 560


def test_ligne_unique_immense_signale_le_defilement(qapp):
    assert "à faire défiler" in _dialogue("echo " + "mot " * 3000)._info.text()


@pytest.mark.parametrize("titre, attendu", [
    ("Abandonner le déplacement", "Ne rien faire"),
    ("Forcer l'arrêt de la mise à jour", "Ne rien faire"),
    ("Supprimer le volume", "Annuler"),
    ("", "Annuler"),
])
def test_renoncer_ne_se_confond_pas_avec_abandonner(titre, attendu):
    assert libelle_renoncement(titre) == attendu


@pytest.mark.parametrize("danger", [True, False])
def test_avertissement_de_la_suite_reste_en_rouge(qapp, danger):
    dialogue = _dialogue("mkfs.ext4 /dev/sdb1", danger=danger,
                         description="Formater ?\n\n⚠ Tout sera effacé.")
    suite = next(l for l in dialogue.findChildren(QLabel) if l.text().startswith("⚠"))
    assert (COLORS["danger"] in suite.styleSheet()) is danger
