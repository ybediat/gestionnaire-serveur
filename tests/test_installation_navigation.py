"""Tests de la logique de navigation Préparer / Dérouler (brique lisibilité,
27/08/2026, point 5) — fonction pure, sans Qt.
"""
from modules.installation import doit_revenir_a_preparer


def test_primaire_deconnecte_repasse_sur_preparer():
    assert doit_revenir_a_preparer(
        primaire_connecte=False, parcours_multicible=False, second_connecte=False
    )


def test_primaire_connecte_parcours_simple_reste_sur_derouler():
    assert not doit_revenir_a_preparer(
        primaire_connecte=True, parcours_multicible=False, second_connecte=False
    )


def test_multicible_sans_second_connecte_repasse_sur_preparer():
    assert doit_revenir_a_preparer(
        primaire_connecte=True, parcours_multicible=True, second_connecte=False, parcours_id="sauvegarde_distante"
    )


def test_postgresql_sans_second_connecte_reste_sur_derouler():
    """Le parcours postgresql accepte d'avoir uniquement le primaire connecté au début."""
    assert not doit_revenir_a_preparer(
        primaire_connecte=True, parcours_multicible=True, second_connecte=False, parcours_id="postgresql"
    )


def test_multicible_avec_second_deja_connecte_reste_sur_derouler():
    """Les deux liaisons sont déjà en place : rebondir serait un aller-retour
    pour rien (nuance discutée avec Yannis)."""
    assert not doit_revenir_a_preparer(
        primaire_connecte=True, parcours_multicible=True, second_connecte=True
    )


def test_primaire_deconnecte_prime_sur_le_second_deja_connecte():
    """Le primaire déconnecté rebondit même si le second, lui, est connecté —
    le primaire est le socle, pas le second."""
    assert doit_revenir_a_preparer(
        primaire_connecte=False, parcours_multicible=True, second_connecte=True
    )
