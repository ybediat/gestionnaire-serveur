"""Tests de la logique pure de `ui/helpers.GraphiqueCourbe` (brique 76) :
axe de temps, découpage aux trous, réduction du nombre de points affichés —
tout ce qui ne dépend pas de Qt (pas de tests de widgets, voir CLAUDE.md).
"""
from datetime import datetime, timedelta

from ui.helpers import (
    _paquets_par_segment,
    _parser_horodatages,
    _pas_horaire_lisible,
    _segments_sans_trou,
    derniere_mesure,
    graduations_temporelles,
    pentes_monotones,
    preparer_serie_temporelle,
)


def _suite(debut: str, pas_secondes: float, n: int) -> list[datetime]:
    base = datetime.strptime(debut, "%Y-%m-%dT%H:%M:%S")
    return [base + timedelta(seconds=i * pas_secondes) for i in range(n)]


# ------------------------------------------------------------- parsing brut
def test_parser_horodatages_valides():
    resultat = _parser_horodatages(["2026-09-27T10:00:00", "2026-09-27T10:00:20"])
    assert resultat == [
        datetime(2026, 9, 27, 10, 0, 0), datetime(2026, 9, 27, 10, 0, 20),
    ]


def test_parser_horodatages_vide_ou_absent():
    assert _parser_horodatages(None) is None
    assert _parser_horodatages([]) is None


def test_parser_horodatages_une_seule_valeur_invalide_invalide_tout():
    """Un seul horodatage illisible fait retomber sur l'ancien espacement par
    index plutôt que planter — voir `GraphiqueCourbe.definir`."""
    assert _parser_horodatages(["2026-09-27T10:00:00", "n'importe quoi"]) is None


# --------------------------------------------------------------- pas horaire
def test_pas_horaire_lisible_choisit_un_palier_rond():
    assert _pas_horaire_lisible(3600) == 900        # 1 h → graduations /15 min
    assert _pas_horaire_lisible(12 * 3600) == 3 * 3600
    assert _pas_horaire_lisible(3 * 24 * 3600) == 24 * 3600
    assert _pas_horaire_lisible(0) == _pas_horaire_lisible(-5)


# ------------------------------------------------------------- segmentation
def test_segments_sans_trou_une_seule_tranche_si_regulier():
    horodatages = _suite("2026-09-27T10:00:00", 20, 10)
    assert _segments_sans_trou(horodatages) == [(0, 10)]


def test_segments_sans_trou_coupe_a_un_ecart_anormal():
    """Même trou volontaire que la fixture de la brique 75 (25/09 → 27/09) :
    l'appli ne doit pas relier les deux bords comme si de rien n'était."""
    avant = _suite("2026-09-25T10:00:00", 20, 5)
    apres = _suite("2026-09-27T10:00:00", 20, 5)
    horodatages = avant + apres
    assert _segments_sans_trou(horodatages) == [(0, 5), (5, 10)]


def test_segments_sans_trou_moins_de_deux_points():
    assert _segments_sans_trou([]) == [(0, 0)]
    assert _segments_sans_trou([datetime(2026, 9, 27)]) == [(0, 1)]


# -------------------------------------------------------------- regroupement
def test_paquets_par_segment_sans_reduction_si_deja_sous_la_cible():
    assert _paquets_par_segment(5, 10) == [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5)]


def test_paquets_par_segment_reduit_a_la_cible():
    paquets = _paquets_par_segment(100, 10)
    assert len(paquets) == 10
    # Couvre tout l'intervalle sans trou ni chevauchement.
    assert paquets[0][0] == 0
    assert paquets[-1][1] == 100
    for (debut_a, fin_a), (debut_b, _fin_b) in zip(paquets, paquets[1:]):
        assert fin_a == debut_b


def test_paquets_par_segment_longueur_nulle():
    assert _paquets_par_segment(0, 10) == []


# -------------------------------------------------- série temporelle affichée
def test_preparer_serie_temporelle_fractions_croissantes_de_0_a_1():
    horodatages = _suite("2026-09-27T10:00:00", 20, 5)
    valeurs = [1.0, 2.0, 3.0, 4.0, 5.0]
    segments = preparer_serie_temporelle(horodatages, valeurs, cible_points=100)
    assert len(segments) == 1
    fractions = [f for f, _v in segments[0]]
    assert fractions[0] == 0.0
    assert fractions[-1] == 1.0
    assert fractions == sorted(fractions)


def test_preparer_serie_temporelle_coupe_aux_trous():
    avant = _suite("2026-09-25T10:00:00", 20, 3)
    apres = _suite("2026-09-27T10:00:00", 20, 3)
    horodatages = avant + apres
    valeurs = [1.0, 1.0, 1.0, 9.0, 9.0, 9.0]
    segments = preparer_serie_temporelle(horodatages, valeurs, cible_points=100)
    assert len(segments) == 2
    assert all(v == 1.0 for _f, v in segments[0])
    assert all(v == 9.0 for _f, v in segments[1])


def test_preparer_serie_temporelle_reduit_le_nombre_de_points():
    """Un historique de plusieurs jours à 20 s ne doit pas dessiner des
    milliers de points en dents de scie — voir le bug du débit disque."""
    horodatages = _suite("2026-09-25T00:00:00", 20, 1000)
    valeurs = [float(i % 7) for i in range(1000)]
    segments = preparer_serie_temporelle(horodatages, valeurs, cible_points=50)
    assert len(segments[0]) <= 55  # marge pour l'arrondi du dernier paquet


def test_preparer_serie_temporelle_moyenne_les_valeurs_par_paquet():
    # cible_points=2 ici (le regroupement garde toujours au moins 2 paquets
    # par segment — sans quoi aucune ligne ne serait dessinable).
    horodatages = _suite("2026-09-27T10:00:00", 20, 6)
    valeurs = [0.0, 0.0, 0.0, 30.0, 30.0, 30.0]
    segments = preparer_serie_temporelle(horodatages, valeurs, cible_points=2)
    assert len(segments[0]) == 2
    assert [round(v, 3) for _f, v in segments[0]] == [0.0, 30.0]


def test_preparer_serie_temporelle_un_seul_point():
    assert preparer_serie_temporelle([datetime(2026, 9, 27)], [3.0], 10) == [[(0.0, 3.0)]]


# --------------------------------------------------------------- graduations
def test_graduations_temporelles_heure_minute_sur_une_fenetre_courte():
    debut = datetime(2026, 9, 27, 10, 0, 0)
    fin = datetime(2026, 9, 27, 11, 0, 0)
    graduations = graduations_temporelles(debut, fin)
    assert graduations  # au moins une graduation sur 1 h
    for fraction, libelle, changement_jour in graduations:
        assert 0.0 <= fraction <= 1.0
        assert not changement_jour
        assert ":" in libelle  # "HH:MM", pas une date


def test_graduations_temporelles_marque_le_changement_de_jour():
    debut = datetime(2026, 9, 26, 20, 0, 0)
    fin = datetime(2026, 9, 28, 4, 0, 0)
    graduations = graduations_temporelles(debut, fin)
    changements = [libelle for _f, libelle, jour in graduations if jour]
    assert changements  # au moins un passage à minuit sur > 1 jour
    for libelle in changements:
        assert "/" in libelle  # "JJ/MM", pas une heure


def test_graduations_temporelles_span_nul_ou_negatif():
    instant = datetime(2026, 9, 27, 10, 0, 0)
    assert graduations_temporelles(instant, instant) == [(0.0, "10:00", False)]


# ------------------------------------- historique Glances + relevés en direct
def test_segments_sans_trou_juge_chaque_ecart_par_ses_voisins():
    """Cas réel du 18/12/2026 : points lus dans Glances tous les 50 s, puis
    relevés en direct toutes les 4 s, puis 2 min 39 sans relevé (page
    masquée). La médiane de toute la fenêtre (50 s) laissait passer ce trou."""
    glances = _suite("2026-12-18T12:00:00", 50, 60)
    direct = _suite("2026-12-18T12:50:04", 4, 15)
    reprise = _suite(direct[-1].strftime("%Y-%m-%dT%H:%M:%S"), 4, 10)
    reprise = [h + timedelta(seconds=159) for h in reprise]
    horodatages = glances + direct + reprise
    assert _segments_sans_trou(horodatages) == [(0, 75), (75, 85)]


def test_segments_sans_trou_garde_les_ecarts_de_50s_lus_dans_glances():
    assert _segments_sans_trou(_suite("2026-12-18T12:00:00", 50, 40)) == [(0, 40)]


def test_preparer_serie_temporelle_coupe_aux_mesures_absentes():
    """La température n'existe pas dans l'historique lu dans Glances : ces
    points valent None, la courbe ne commence qu'aux relevés en direct mais
    garde l'axe de temps de toute la série."""
    horodatages = _suite("2026-12-18T12:00:00", 10, 6)
    valeurs = [None, None, None, 40.0, 41.0, 42.0]
    segments = preparer_serie_temporelle(horodatages, valeurs, cible_points=100)
    assert len(segments) == 1
    assert segments[0][0] == (0.6, 40.0)
    assert segments[0][-1] == (1.0, 42.0)


def test_derniere_mesure_ignore_les_points_sans_valeur():
    horodatages = _suite("2026-12-18T12:00:00", 10, 5)
    assert derniere_mesure(horodatages, [1.0, 2.0, 3.0, None, None]) == (0.5, 3.0)
    assert derniere_mesure(None, [1.0, 2.0]) == (1.0, 2.0)
    assert derniere_mesure(horodatages, [None] * 5) is None


def _bezier(p0, c1, c2, p3, t):
    u = 1 - t
    return tuple(u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * d
                 for a, b, c, d in zip(p0, c1, c2, p3))


def test_pentes_monotones_sans_recul_ni_depassement():
    """Écart de 159 s puis de 3 s (cas du « crochet » de la charge) : le
    tracé lissé avance toujours vers la droite et reste entre les mesures."""
    points = [(0.0, 3.0), (10.0, 3.0), (169.0, 12.0), (172.0, 14.0), (182.0, 13.5)]
    pentes = pentes_monotones(points)
    for i in range(len(points) - 1):
        (x1, y1), (x2, y2) = points[i], points[i + 1]
        tiers = (x2 - x1) / 3
        c1 = (x1 + tiers, y1 + pentes[i] * tiers)
        c2 = (x2 - tiers, y2 - pentes[i + 1] * tiers)
        precedent = x1
        for k in range(1, 21):
            x, y = _bezier((x1, y1), c1, c2, (x2, y2), k / 20)
            assert x >= precedent - 1e-9
            assert min(y1, y2) - 1e-9 <= y <= max(y1, y2) + 1e-9
            precedent = x


def test_pentes_monotones_plateau_reste_plat():
    assert pentes_monotones([(0.0, 5.0), (1.0, 5.0), (2.0, 5.0)]) == [0.0, 0.0, 0.0]
