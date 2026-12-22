"""tests/test_backups_progression.py — chien de garde de progression (brique 04).

Fonction pure `maj_progression` : décide si une sauvegarde en cours est bloquée
(taille qui ne grossit plus depuis le seuil), sans Qt. Il n'y a aucun plafond de
durée : seule l'absence de progression déclenche l'interruption.
"""
from modules.backups import maj_progression


def test_croissance_reinitialise_lhorloge():
    taille, ts, bloque = maj_progression(0, 100.0, 50, 105.0, 300)
    assert taille == 50          # nouvelle taille retenue
    assert ts == 105.0           # horloge repoussée à l'instant courant
    assert bloque is False


def test_stagnation_sous_le_seuil_ok():
    taille, ts, bloque = maj_progression(50, 100.0, 50, 200.0, 300)
    assert taille == 50
    assert ts == 100.0           # horloge inchangée (pas de croissance)
    assert bloque is False       # 100 s < 300 s


def test_stagnation_au_dela_du_seuil_bloque():
    taille, ts, bloque = maj_progression(50, 100.0, 50, 401.0, 300)
    assert bloque is True        # 301 s ≥ 300 s
    assert taille == 50
    assert ts == 100.0


def test_seuil_exact_bloque():
    _, _, bloque = maj_progression(50, 100.0, 50, 400.0, 300)
    assert bloque is True        # borne : (400-100) == seuil → bloqué


def test_taille_qui_diminue_ne_reinitialise_pas():
    # Cas théorique (fichier tronqué) : ce n'est pas une croissance, l'horloge tient.
    taille, ts, bloque = maj_progression(50, 100.0, 40, 200.0, 300)
    assert taille == 50
    assert ts == 100.0
    assert bloque is False


def test_progression_continue_ne_bloque_jamais():
    # Une sauvegarde longue mais qui avance : jamais interrompue, même après 1 h.
    taille, ts = 0, 0.0
    for seconde in range(0, 3600, 2):        # relevés toutes les 2 s pendant 1 h
        taille, ts, bloque = maj_progression(taille, ts, taille + 1000, float(seconde), 300)
        assert bloque is False
