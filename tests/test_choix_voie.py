"""Tests de core/choix_voie.py : carrefour, rappel et alerte de voie (sans Qt)."""
from core import choix_voie as cv
from core.parcours import charger_tous_les_parcours


def _acces():
    for p, _e, _c in charger_tous_les_parcours():
        if p.parcours_id == "acces_services":
            return p
    raise AssertionError("parcours acces_services introuvable")


def test_carrefour_sans_detection_met_la_recommandee_en_avant():
    p = _acces()
    cartes = cv.cartes_carrefour(p)
    assert len(cartes) == len(p.embranchement.voies)
    assert cartes[0].voie_id == p.embranchement.recommandee
    assert cartes[0].en_avant and cartes[0].badge == "Conseillée"
    assert sum(c.en_avant for c in cartes) == 1
    assert all(c.libelle_bouton == "Prendre cette voie" for c in cartes)


def test_carrefour_detection_met_en_avant_sans_choisir():
    p = _acces()
    cartes = cv.cartes_carrefour(p, "modulaire")
    assert cartes[0].voie_id == "modulaire"
    assert cartes[0].badge == "Déjà sur ce serveur"
    assert cartes[0].libelle_bouton == "Reprendre cette voie"
    # Plus de badge « Conseillée » quand une voie est détectée.
    assert not any(c.badge == "Conseillée" for c in cartes)


def test_carrefour_compte_tronc_commun_et_voie():
    p = _acces()
    total = {c.voie_id: c.nb_etapes for c in cv.cartes_carrefour(p)}
    communes = sum(1 for e in p.etapes if not e.voie)
    assert all(n > communes for n in total.values())


def test_detection_inconnue_ignoree():
    p = _acces()
    cartes = cv.cartes_carrefour(p, "inexistante")
    assert cartes[0].voie_id == p.embranchement.recommandee


def test_alerte_si_autre_voie_installee():
    p = _acces()
    texte = cv.alerte_autre_voie(p, "pangolin", "modulaire")
    assert "NPM" in texte and "Pangolin" in texte
    assert cv.alerte_autre_voie(p, "pangolin", "pangolin") == ""
    assert cv.alerte_autre_voie(p, "pangolin", "") == ""
    assert cv.alerte_autre_voie(p, "", "modulaire") == ""


def test_parcours_sans_embranchement():
    for p, _e, _c in charger_tous_les_parcours():
        if p.embranchement is None:
            assert cv.cartes_carrefour(p) == []
            assert cv.alerte_autre_voie(p, "x", "y") == ""
            break
