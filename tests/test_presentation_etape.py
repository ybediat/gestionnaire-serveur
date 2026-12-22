"""tests/test_presentation_etape.py — ce que l'écran « Dérouler » dit d'une étape.

Logique pure (`core/presentation_etape.py`), sans Qt : situation, pastilles, ruban
d'action. Un test parcourt aussi TOUS les parcours livrés : aucune étape ne doit
laisser le ruban muet.
"""
from __future__ import annotations

from core.parcours import BlocAColler, Commande, Etape, Etat, charger_tous_les_parcours
from core.presentation_etape import (
    LIGNES_RUBAN_MAX,
    pastilles_etape,
    ruban_action,
    situation_etape,
    texte_brut,
)


def _etape(etape_id="e", **kw) -> Etape:
    return Etape(etape_id=etape_id, titre=kw.pop("titre", etape_id), explication="x", **kw)


# ----------------------------------------------------------------- situation
def test_situation_chapitre_et_rang():
    etapes = [
        _etape("a", section="Premier chapitre"),
        _etape("b"),
        _etape("c", section="Second chapitre"),
        _etape("d"),
    ]
    assert situation_etape(etapes, "a").texte() == "Premier chapitre · étape 1 sur 4"
    # Un chapitre vaut jusqu'au prochain : « b » est encore dans le premier.
    assert situation_etape(etapes, "b").section == "Premier chapitre"
    assert situation_etape(etapes, "d").texte() == "Second chapitre · étape 4 sur 4"


def test_situation_sans_chapitre_et_inconnue():
    etapes = [_etape("a"), _etape("b")]
    assert situation_etape(etapes, "b").texte() == "Étape 2 sur 2"
    assert situation_etape(etapes, "zzz") is None


# ----------------------------------------------------------------- pastilles
def test_pastilles_qui_agit_et_prudence():
    assert pastilles_etape(_etape()) == ("L'appli le fait",)
    assert pastilles_etape(_etape(type="manuelle")) == ("À faire vous-même",)
    assert pastilles_etape(_etape(type="speciale", action_id="x")) == ("Geste guidé par l'appli",)
    assert pastilles_etape(_etape(optionnelle=True, sensible=True)) == (
        "L'appli le fait", "Optionnelle", "Demande confirmation",
    )


# ------------------------------------------------------------------- ruban
def test_texte_brut_retire_liens_gras_et_code():
    assert texte_brut("Installe le [dépôt](lexique:depot) avec **apt** : `apt-get`") == (
        "Installe le dépôt avec apt : apt-get"
    )


def test_ruban_a_faire_reprend_les_legendes():
    etape = _etape(commandes=(Commande("sudo mkdir -p /x", legende="Crée le dossier."),))
    ruban = ruban_action(etape, Etat.A_FAIRE, ["Crée le dossier."], "Suite")
    assert ruban.titre == "Exécuter va :"
    assert ruban.lignes == ("Crée le dossier.",)
    assert ruban.principal == "executer"


def test_ruban_commande_sans_legende_renvoie_sans_recopier_la_commande():
    etape = _etape(commandes=(Commande("sudo rm_secret_cmd"),))
    ruban = ruban_action(etape, Etat.NON_VERIFIEE, [""], None)
    assert "rm_secret_cmd" not in " ".join(ruban.lignes)
    assert ruban.lignes == ("Lance la commande 1 (voir ci-dessous).",)


def test_ruban_borne_les_lignes_et_dit_combien_restent():
    cmds = tuple(Commande(f"echo {i}", legende=f"Fait {i}.") for i in range(6))
    ruban = ruban_action(_etape(commandes=cmds), Etat.A_FAIRE, [c.legende for c in cmds], None)
    assert len(ruban.lignes) == LIGNES_RUBAN_MAX
    assert ruban.lignes[-1] == "… et 4 autres commandes (voir ci-dessous)."


def test_ruban_sensible_previent_de_la_confirmation():
    etape = _etape(sensible=True, commandes=(Commande("echo", legende="Fait."),))
    ruban = ruban_action(etape, Etat.A_FAIRE, ["Fait."], None)
    assert ruban.lignes[-1] == "Une confirmation vous sera demandée avant."


def test_ruban_echec_propose_de_relancer():
    etape = _etape(commandes=(Commande("echo", legende="Fait."),))
    assert ruban_action(etape, Etat.ECHOUEE, ["Fait."], None).titre == "Relancer va :"


def test_ruban_manuelle_pousse_a_cocher():
    ruban = ruban_action(_etape(type="manuelle"), Etat.A_FAIRE, [], "Suite")
    assert ruban.principal == "cocher"
    assert ruban.lignes[-1] == "Puis cochez « C'est fait »."
    avec_blocs = _etape(type="manuelle", blocs=(BlocAColler("a.yaml", "x"),))
    assert "blocs" in ruban_action(avec_blocs, Etat.A_FAIRE, [], None).lignes[0]


def test_ruban_etape_terminee_met_en_avant_la_suivante():
    etape = _etape(commandes=(Commande("echo", legende="Fait."),))
    for etat in (Etat.REUSSIE, Etat.DEJA_FAIT, Etat.COCHEE, Etat.PASSEE, Etat.NON_CONCERNEE):
        ruban = ruban_action(etape, etat, ["Fait."], "Étape deux")
        assert ruban.principal == "suivant"
        assert ruban.lignes[-1] == "Prochaine étape : Étape deux"
    derniere = ruban_action(etape, Etat.REUSSIE, ["Fait."], None)
    assert derniere.principal == "aucun"
    assert derniere.lignes == ("C'était la dernière étape.",)


def test_ruban_en_cours_ne_propose_aucun_bouton():
    etape = _etape(commandes=(Commande("echo", legende="Fait."),))
    ruban = ruban_action(etape, Etat.EN_COURS, ["Fait."], "Suite")
    assert ruban.principal == "aucun"
    assert ruban.lignes == ("Fait.",)


# ------------------------------------------------- tous les parcours livrés
def test_aucune_etape_livree_ne_laisse_le_ruban_muet():
    for parcours, _etat, _checks in charger_tous_les_parcours():
        for numero, etape in enumerate(parcours.etapes, start=1):
            legendes = [c.legende for c in etape.commandes]
            for etat in (Etat.A_FAIRE, Etat.ECHOUEE, Etat.EN_COURS, Etat.REUSSIE):
                ruban = ruban_action(etape, etat, legendes, "Suite")
                assert ruban.titre, (parcours.parcours_id, etape.etape_id, etat)
                if etat != Etat.EN_COURS:
                    assert ruban.lignes, (parcours.parcours_id, etape.etape_id, etat)
            assert pastilles_etape(etape)
            assert situation_etape(parcours.etapes, etape.etape_id).numero == numero


# --------------------------------------------------------------- chapitres
def test_chapitres_regroupent_les_etapes_comme_la_liste():
    from core.presentation_etape import chapitres

    etapes = [
        _etape("a"),                                  # avant tout chapitre
        _etape("b", section="Premier"),
        _etape("c"),
        _etape("d", section="Second"),
        _etape("e", section="Second"),                # même chapitre : pas de coupure
    ]
    groupes = chapitres(etapes)
    assert [(g.titre, g.etape_ids) for g in groupes] == [
        ("", ("a",)),
        ("Premier", ("b", "c")),
        ("Second", ("d", "e")),
    ]


def test_chapitres_parcours_sans_chapitre_donne_un_seul_groupe():
    from core.presentation_etape import chapitres

    assert [len(g.etape_ids) for g in chapitres([_etape("a"), _etape("b")])] == [2]
    assert chapitres([]) == []


def test_chapitres_couvrent_chaque_etape_livree_une_fois():
    from core.presentation_etape import chapitres

    for parcours, _etat, _checks in charger_tous_les_parcours():
        ids = [i for g in chapitres(parcours.etapes) for i in g.etape_ids]
        assert ids == [e.etape_id for e in parcours.etapes], parcours.parcours_id
