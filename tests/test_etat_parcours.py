"""État des parcours rangé sur le serveur (core/etat_parcours.py) — sans Qt widgets."""
from __future__ import annotations

from datetime import datetime, timezone

from core import etat_parcours as ep
from core import etat_serveur as es
from core.bibliotheque_parcours import (
    EN_COURS, FAIT, PAS_COMMENCE, carte_reprendre, repere_reprise, resume_parcours,
)
from core.parcours import Etape, Etat, Parcours
from core.profils import CHAMPS_OUBLIES, PROFIL_DEFAULTS


def _parcours() -> Parcours:
    return Parcours("essai", "Essai", "### Un essai", (
        Etape("a", "Étape A", "", section="Un", check="test a"),
        Etape("b", "Étape B", "", section="Un", check="test b"),
        Etape("m", "À la main", "", section="Deux", type="manuelle"),
        Etape("c", "Étape C", "", section="Deux", check="test c"),
    ))


# ----------------------------------------------------- correspondance d'états
def test_correspondance_moteur_vers_range():
    assert ep.valeur_rangee(Etat.DEJA_FAIT) == ep.EN_PLACE
    assert ep.valeur_rangee(Etat.REUSSIE) == ep.EN_PLACE
    assert ep.valeur_rangee(Etat.COCHEE) == ep.COCHEE
    assert ep.valeur_rangee(Etat.PASSEE) == ep.PASSEE
    assert ep.valeur_rangee(Etat.A_FAIRE) == ep.A_FAIRE
    assert ep.valeur_rangee(Etat.ECHOUEE) == ep.A_FAIRE
    assert ep.valeur_rangee(Etat.NON_CONCERNEE) is ep.RETIRER
    assert ep.valeur_rangee(Etat.NON_VERIFIEE) is None
    assert ep.valeur_rangee(Etat.EN_COURS) is None


def test_correspondance_range_vers_affichage():
    assert ep.etat_depuis_valeur(ep.EN_PLACE) == Etat.DEJA_FAIT
    assert ep.etat_depuis_valeur(ep.COCHEE) == Etat.COCHEE
    assert ep.etat_depuis_valeur(ep.PASSEE) == Etat.PASSEE
    assert ep.etat_depuis_valeur(ep.A_FAIRE) == Etat.A_FAIRE
    assert ep.etat_depuis_valeur("bizarre") is None


# ----------------------------------------------------------------- validation
def test_validation_accepte_la_forme_attendue():
    assert ep.valide({})
    assert ep.valide({"base_saine": {"etapes": {"ufw": "en_place", "m": "cochee"},
                                     "verifie_le": "2026-12-24T11:22:07Z"}})
    # Parcours inconnu de cette version, mais bien formé : accepté (gardé tel quel).
    assert ep.valide({"parcours_futur": {"etapes": {"x": "a_faire"}}})


def test_validation_refuse_le_reste():
    assert not ep.valide([])
    assert not ep.valide({"Base": {"etapes": {}}})                     # identifiant
    assert not ep.valide({"p": {"etapes": {"x": "fait"}}})             # valeur inconnue
    assert not ep.valide({"p": {"etapes": {"x": "en_place"}, "cmd": "rm"}})  # clé en trop
    assert not ep.valide({"p": {"etapes": {"x": "en_place"}, "verifie_le": "hier"}})
    assert not ep.valide({"p": {"etapes": ["x"]}})
    assert not ep.valide({"p": {"etapes": {"../x": "en_place"}}})
    trop = {f"p{i}": {"etapes": {"x": "en_place"}} for i in range(ep.MAX_PARCOURS + 1)}
    assert not ep.valide(trop)
    etapes = {f"e{i}": "en_place" for i in range(ep.MAX_ETAPES + 1)}
    assert not ep.valide({"p": {"etapes": etapes}})


def test_cle_rangee_sur_le_serveur_et_oubliee():
    assert "etat_parcours" in es.CLES_SERVEUR
    assert PROFIL_DEFAULTS["etat_parcours"] == {}
    assert "etat_parcours" in CHAMPS_OUBLIES
    acceptes, refusees = es.valider_reglages({
        "etat_parcours": {"p": {"etapes": {"x": "en_place"}}},
    })
    assert acceptes == {"etat_parcours": {"p": {"etapes": {"x": "en_place"}}}}
    acceptes, refusees = es.valider_reglages({"etat_parcours": {"p": {"etapes": {"x": "oui"}}}})
    assert acceptes == {} and refusees == ["etat_parcours"]


# ----------------------------------------------------------------- mise à jour
def test_appliquer_note_retire_et_date():
    etat = ep.appliquer({}, "p", {"a": ep.EN_PLACE, "b": ep.A_FAIRE}, "2026-12-24T10:00:00Z")
    assert etat == {"p": {"etapes": {"a": "en_place", "b": "a_faire"},
                          "verifie_le": "2026-12-24T10:00:00Z"}}
    suite = ep.appliquer(etat, "p", {"b": ep.RETIRER})
    assert suite["p"]["etapes"] == {"a": "en_place"}
    assert suite["p"]["verifie_le"] == "2026-12-24T10:00:00Z"   # pas de nouvelle date
    assert etat["p"]["etapes"] == {"a": "en_place", "b": "a_faire"}   # jamais en place
    assert ep.appliquer(suite, "p", {"a": ep.RETIRER}) == {}


def test_verifier_corrige_dans_les_deux_sens():
    etat = {"p": {"etapes": {"a": "en_place", "b": "a_faire"}}}
    etat = ep.appliquer(etat, "p", {"a": ep.valeur_rangee(Etat.A_FAIRE),
                                    "b": ep.valeur_rangee(Etat.DEJA_FAIT)})
    assert etat["p"]["etapes"] == {"a": "a_faire", "b": "en_place"}


def test_manuelle_sans_check_reste_cochee():
    """« C'est fait » sur une étape à la main sans check : rangé, repris par le
    moteur (déclaration), jamais effacé par une vérification (qui la saute)."""
    etat = ep.appliquer({}, "essai", {"m": ep.valeur_rangee(Etat.COCHEE)})
    assert ep.COCHEE in ep.VALEURS_A_AMORCER
    # « Tout vérifier » ne touche pas aux étapes manuelles sans check : seules
    # les étapes vérifiées changent, la coche reste.
    etat = ep.appliquer(etat, "essai", {"a": ep.EN_PLACE, "c": ep.A_FAIRE})
    assert etat["essai"]["etapes"]["m"] == "cochee"
    # Elle ne part qu'avec « Décocher ».
    etat = ep.appliquer(etat, "essai", {"m": ep.RETIRER})
    assert "m" not in etat["essai"]["etapes"]


# ------------------------------------------------------------------- fusion
def test_fusion_deux_pc_deux_parcours_ne_s_ecrasent_pas():
    base = {"p1": {"etapes": {"a": "a_faire"}}}
    local = {"p1": {"etapes": {"a": "en_place"}, "verifie_le": "2026-12-24T10:00:00Z"}}
    serveur = {"p1": {"etapes": {"a": "a_faire"}},
               "p2": {"etapes": {"x": "en_place"}, "verifie_le": "2026-12-24T09:00:00Z"}}
    fusion, garde = ep.fusionner(local, base, serveur)
    assert fusion["p1"]["etapes"] == {"a": "en_place"}       # changé ici
    assert fusion["p2"]["etapes"] == {"x": "en_place"}       # venu de l'autre PC
    assert garde


def test_fusion_meme_parcours_etapes_differentes():
    base = {"p": {"etapes": {"a": "a_faire", "b": "a_faire"}}}
    local = {"p": {"etapes": {"a": "en_place", "b": "a_faire"}}}
    serveur = {"p": {"etapes": {"a": "a_faire", "b": "en_place"},
                     "verifie_le": "2026-12-24T12:00:00Z"}}
    fusion, _garde = ep.fusionner(local, base, serveur)
    assert fusion["p"]["etapes"] == {"a": "en_place", "b": "en_place"}
    assert fusion["p"]["verifie_le"] == "2026-12-24T12:00:00Z"


def test_fusion_retrait_local_et_retrait_serveur():
    base = {"p": {"etapes": {"a": "cochee", "b": "en_place"}}}
    local = {"p": {"etapes": {"b": "en_place"}}}                 # décochée ici
    serveur = {"p": {"etapes": {"a": "cochee"}}}                 # retirée là-bas
    fusion, _garde = ep.fusionner(local, base, serveur)
    assert fusion == {}


def test_fusion_sans_base_le_serveur_l_emporte_sauf_ce_qu_il_ignore():
    local = {"p": {"etapes": {"a": "en_place", "b": "en_place"}}}
    serveur = {"p": {"etapes": {"a": "a_faire"}}}
    fusion, garde = ep.fusionner(local, None, serveur)
    assert fusion["p"]["etapes"] == {"a": "a_faire", "b": "en_place"}
    assert not garde


def test_fusion_a_trois_du_fichier_d_etat_passe_par_les_etapes():
    local = es.Instantane({"etat_parcours": {"p1": {"etapes": {"a": "en_place"}}}}, {})
    base = es.Instantane({"etat_parcours": {}}, {})
    serveur = {"etat_parcours": {"p2": {"etapes": {"x": "a_faire"}}}}
    cible, gardees = es.fusionner_trois(local, base, serveur, {})
    assert cible.reglages["etat_parcours"] == {
        "p1": {"etapes": {"a": "en_place"}}, "p2": {"etapes": {"x": "a_faire"}}}
    assert gardees == ["etat_parcours"]


# ------------------------------------------------------------------ affichage
def test_etats_affiches_session_remplace_le_souvenir():
    etat = {"essai": {"etapes": {"a": "en_place", "b": "a_faire"}}}
    affiches = ep.etats_affiches(etat, "essai", {"b": Etat.REUSSIE, "c": Etat.NON_VERIFIEE})
    assert affiches == {"a": Etat.DEJA_FAIT, "b": Etat.REUSSIE}


def test_dates_en_francais_a_paris():
    assert ep.date_fr("2026-12-24T23:30:00Z") == "25/12/2026"      # UTC+1 l'hiver
    assert ep.date_fr("n'importe quoi") == ""
    moment = datetime(2026, 7, 1, 8, 5, tzinfo=timezone.utc)
    assert ep.date_heure_fr(moment) == "le 01/07/2026 à 10:05"     # UTC+2 l'été
    etat = {"p": {"etapes": {"a": "en_place"}, "verifie_le": "2026-12-01T09:00:00Z"}}
    assert ep.date_verification(etat, "p") == "01/12/2026"
    assert ep.date_verification(etat, "autre") == ""


def test_resume_depuis_l_etat_range():
    parcours = _parcours()
    etat = {"essai": {"etapes": {"a": "en_place", "b": "en_place"},
                      "verifie_le": "2026-12-01T09:00:00Z"}}
    resume = resume_parcours(parcours, ep.etats_affiches(etat, "essai"),
                             verifie_le=ep.date_verification(etat, "essai"))
    assert resume.avancement == EN_COURS
    assert resume.fait == 2 and resume.total == 4
    assert resume.segments == (("Un", 2, 2), ("Deux", 0, 2))
    assert resume.prochaine == ("m", "À la main")
    assert resume.verifie_le == "01/12/2026"
    tout = {"essai": {"etapes": {e.etape_id: "en_place" for e in parcours.etapes}}}
    assert resume_parcours(parcours, ep.etats_affiches(tout, "essai")).avancement == FAIT
    rien = {"essai": {"etapes": {e.etape_id: "a_faire" for e in parcours.etapes}}}
    assert resume_parcours(parcours, ep.etats_affiches(rien, "essai")).avancement == PAS_COMMENCE


def test_reprendre_depuis_l_etat_range():
    parcours = _parcours()
    etat = {"essai": {"etapes": {"a": "en_place", "b": "en_place", "m": "cochee"}}}
    reprise = carte_reprendre(
        repere_reprise("serveur", "essai", "a"), "serveur", {"essai": parcours},
        {"essai": ep.etats_affiches(etat, "essai")}, {})
    assert reprise is not None and reprise.etape_id == "c"


# ------------------------------------------------- message après Tout vérifier
TITRES = {"a": "Étape A", "b": "Étape B", "c": "Étape C"}


def test_bilan_trouvees_et_revenues():
    avant = {"a": "a_faire", "b": "en_place", "c": "a_faire"}
    apres = {"a": "en_place", "b": "a_faire", "c": "en_place"}
    assert ep.bilan_verification(avant, apres, TITRES, 3) == (
        "Vérification terminée, état du serveur mis à jour. 2 étapes trouvées déjà "
        "en place. 1 étape revenue à faire : « Étape B »."
    )


def test_bilan_liste_longue_abregee():
    avant = {f"e{i}": "en_place" for i in range(5)}
    apres = {f"e{i}": "a_faire" for i in range(5)}
    titres = {f"e{i}": f"T{i}" for i in range(5)}
    assert ep.bilan_verification(avant, apres, titres, 5).endswith(
        "5 étapes revenues à faire : « T0 », « T1 », « T2 » et 2 autres.")


def test_bilan_rien_n_a_change():
    avant = {"a": "en_place", "b": "a_faire"}
    assert ep.bilan_verification(avant, dict(avant), TITRES, 3) == (
        "Vérification terminée : rien n'a changé.")


def test_bilan_etapes_jamais_verifiees_donnent_le_compte():
    avant = {"a": "en_place"}
    apres = {"a": "en_place", "b": "a_faire"}
    assert ep.bilan_verification(avant, apres, TITRES, 3) == (
        "Vérification terminée, état du serveur mis à jour. 1 étape en place sur 3.")


def test_bilan_premiere_verification_et_non_enregistre():
    assert ep.bilan_verification({}, {"a": "en_place", "b": "a_faire"}, TITRES, 3) == (
        "Vérification terminée, état du serveur mis à jour. 1 étape en place sur 3.")
    texte = ep.bilan_verification({"a": "a_faire"}, {"a": "en_place"}, TITRES, 3,
                                  enregistre=False)
    assert texte.startswith("Vérification terminée (état non enregistré sur ce serveur).")
