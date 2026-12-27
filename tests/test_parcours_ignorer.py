"""« Ignorer » une étape facultative et « Ne plus ignorer » (27/12/2026) — sans
widgets. Demande de Yannis : une étape facultative qu'on ne fera jamais (ne plus
accepter que les clés SSH) restait marquée « à faire »."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from core import etat_parcours as ep
from core.parcours import DeroulementParcours, Etape, Etat, Parcours, charger_parcours
from core.presentation_etape import est_resolue
from test_parcours import _Config, _SshSync

_app = QCoreApplication.instance() or QCoreApplication([])


def _moteur(ssh, *etapes):
    parcours = Parcours("p", "P", "d", tuple(etapes))
    return DeroulementParcours(parcours, ssh, _Config(), user="root", host="srv", actions={})


def test_ignoree_ne_compte_plus_a_faire_et_reste_distincte_d_une_faite():
    assert est_resolue(Etat.PASSEE)
    assert ep.valeur_rangee(Etat.PASSEE) == ep.PASSEE != ep.valeur_rangee(Etat.COCHEE)
    assert ep.etat_depuis_valeur(ep.PASSEE) == Etat.PASSEE


def test_ne_plus_ignorer_revient_a_non_verifiee():
    moteur = _moteur(_SshSync(), Etape("m", "M", "e", type="manuelle", optionnelle=True))
    moteur.passer("m")
    assert moteur.etat("m") == Etat.PASSEE
    moteur.ne_plus_ignorer("m")
    assert moteur.etat("m") == Etat.NON_VERIFIEE
    # Sans effet sur une étape qui n'était pas ignorée.
    moteur.cocher_manuelle("m")
    moteur.ne_plus_ignorer("m")
    assert moteur.etat("m") == Etat.COCHEE


def test_verification_positive_met_l_ignoree_en_place_negative_la_laisse():
    etape = Etape("c", "C", "e", check="test-ok", optionnelle=True)
    positif = _moteur(_SshSync(reponses=[(r"test-ok", 0, "", "")]), etape)
    positif.passer("c")
    positif.verifier("c")
    assert positif.etat("c") == Etat.DEJA_FAIT
    negatif = _moteur(_SshSync(reponses=[(r"test-ok", 1, "", "")]), etape)
    negatif.passer("c")
    negatif.verifier("c")
    assert negatif.etat("c") == Etat.PASSEE


def test_ignoree_reprise_d_une_session_a_l_autre():
    moteur = _moteur(_SshSync(), Etape("c", "C", "e", check="x", optionnelle=True))
    moteur.amorcer({"c": Etat.PASSEE})
    assert moteur.etat("c") == Etat.PASSEE


def test_refuser_les_mots_de_passe_ssh_est_facultative():
    base = charger_parcours("base_saine")[0]
    etape = next(e for e in base.etapes if e.etape_id == "durcir_sshd")
    assert etape.optionnelle and etape.titre == "Ne plus accepter que les clés SSH"
