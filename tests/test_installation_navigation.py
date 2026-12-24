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


# ----------------------------------------------------------------------------
# Champs optionnels de Préparer (domaine, racine des données) : montrés
# seulement si le parcours choisi s'en sert (06/12/2026).
# ----------------------------------------------------------------------------
def test_base_saine_n_affiche_ni_domaine_ni_racine_des_donnees():
    from modules.installation import besoins_champs_optionnels
    from parcours import base_saine

    assert besoins_champs_optionnels(base_saine.get_parcours()) == set()


def test_parcours_qui_utilisent_les_jetons_affichent_leurs_champs():
    from modules.installation import besoins_champs_optionnels
    from parcours import acces_services, docker_apps

    assert "donnees" in besoins_champs_optionnels(docker_apps.get_parcours())
    assert besoins_champs_optionnels(acces_services.get_parcours()) == {"domaine", "donnees"}


# Comparaison d'adresses de « Brancher l'application » (relecture du 06/12/2026).
def test_hote_normalise_ignore_casse_espaces_et_point_final():
    from modules.installation import hote_normalise

    assert hote_normalise("  Serveur.Local.\u00a0") == "serveur.local"
    assert hote_normalise("[fe80::1]") == "fe80::1"
    assert hote_normalise(None) == ""


# Pastille serveur de l'écran d'étape (24/12/2026) : orange quand le parcours
# vise une autre machine que le reste de l'application.
def test_pastille_serveur_meme_autre_deconnecte():
    from modules.installation import niveau_pastille_serveur

    assert niveau_pastille_serveur(False, "srv", "srv") == "deconnecte"
    assert niveau_pastille_serveur(True, "Serveur.Local.", "serveur.local") == "meme"
    assert niveau_pastille_serveur(True, "neuf.local", "serveur.local") == "autre"
    # L'application sans serveur configuré : rien à signaler.
    assert niveau_pastille_serveur(True, "neuf.local", "") == "meme"
