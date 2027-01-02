"""Règle des confirmations des parcours (02/01/2027).

Une fenêtre de confirmation seulement pour un VRAI risque : perdre l'accès au
serveur, couper un service, ou un geste qui se rattrape mal. Elle dit ce risque
(`consequence`) et comment revenir en arrière (`retour`) ; la commande, déjà
lue dans « Ce que l'appli va faire », n'y est que repliée. Une fenêtre sur
chaque écriture finit par ne plus être lue (accoutumance) : ce test empêche
qu'une étape redevienne sensible sans dire pourquoi.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from core.parcours import charger_tous_les_parcours

_app = QCoreApplication.instance() or QCoreApplication([])


def _etapes():
    for parcours, _etat, _checks in charger_tous_les_parcours():
        for etape in parcours.etapes:
            yield parcours.parcours_id, etape


def test_une_etape_sensible_dit_son_risque_et_son_retour():
    incompletes = [
        f"{pid}/{e.etape_id}" for pid, e in _etapes()
        if e.sensible and not (e.consequence.strip() and e.retour.strip())
    ]
    assert not incompletes, f"Étapes sensibles sans conséquence ou retour : {incompletes}"


def test_consequence_et_retour_tiennent_en_une_phrase_sans_markdown():
    """Affichés tels quels dans la fenêtre : pas de saut de ligne ni de markdown."""
    fautives = [
        f"{pid}/{e.etape_id}" for pid, e in _etapes()
        for texte in (e.consequence, e.retour)
        if "\n" in texte or "**" in texte or "](" in texte
    ]
    assert not fautives


def test_pas_de_consequence_sans_fenetre():
    """Une conséquence écrite sur une étape non sensible ne serait jamais lue."""
    orphelines = [
        f"{pid}/{e.etape_id}" for pid, e in _etapes()
        if not e.sensible and (e.consequence or e.retour)
    ]
    assert not orphelines


def test_les_etapes_a_risque_gardent_leur_fenetre():
    """Le classement validé le 02/01/2027 : ces étapes peuvent couper l'accès
    ou un service, elles gardent leur fenêtre."""
    sensibles = {(pid, e.etape_id) for pid, e in _etapes() if e.sensible}
    assert {
        ("base_saine", "durcir_sshd"),
        ("base_saine", "pare_feu"),
        ("base_saine", "dropbear_reseau"),
        ("acces_services", "quitter_pangolin"),
        ("acces_services", "quitter_modulaire"),
        ("catalogue", "pgstats"),
    } <= sensibles


def test_les_etapes_du_coffre_verifient_apres_coup():
    """Pas de fenêtre pour le coffre, mais une vraie vérification : l'action
    dit « fini », le serveur doit le montrer (choix de Yannis, 02/01/2027)."""
    coffre = {e.etape_id: e for pid, e in _etapes() if pid == "coffre_hors_site"}
    for eid in ("reglages", "recepteur", "compte_tunnel", "depot", "nettoyage", "envoi", "kuma"):
        assert not coffre[eid].sensible, eid
        assert coffre[eid].verification, eid


def test_les_etapes_speciales_sans_fenetre_rejouent_leur_check():
    """Étapes spéciales qui ont perdu leur fenêtre le 02/01/2027 et qui ont un
    check : il est rejoué comme vérification quand l'action annonce sa
    réussite (relecture du 02/01/2027 : la clé du tunnel PostgreSQL l'avait
    oublié)."""
    etapes = {(pid, e.etape_id): e for pid, e in _etapes()}
    for cle in (("base_saine", "cle_ssh"), ("base_saine", "dropbear_cle"),
                ("postgresql", "cle_tunnel")):
        etape = etapes[cle]
        assert not etape.sensible, cle
        assert etape.check and etape.verification == etape.check, cle
