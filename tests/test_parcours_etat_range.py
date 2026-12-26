"""Moteur des parcours et état rangé sur le serveur (24/12/2026) — sans widgets.

Le moteur signale ses CONSTATS (`etat_constate`), la fin de « Tout vérifier »
(`verification_terminee`), et reprend les déclarations d'une session précédente
(`amorcer`) sans jamais sauter une vérification.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from core import etat_parcours as ep
from core.parcours import Commande, DeroulementParcours, Etape, Etat, Parcours
from test_parcours import _Config, _SshSync

_app = QCoreApplication.instance() or QCoreApplication([])


def _moteur(parcours, ssh, *, user="root", sudo="secret"):
    return DeroulementParcours(parcours, ssh, _Config(), user=user, host="srv",
                               actions={}, demander_sudo=lambda *_a: sudo)


def _constats(moteur):
    vus = []
    moteur.etat_constate.connect(lambda eid, etat: vus.append((eid, etat)))
    return vus


def test_verification_constatee_et_rangee_dans_les_deux_sens():
    a = Etape("a", "A", "e", check="check-a")
    b = Etape("b", "B", "e", check="check-b")
    ssh = _SshSync(reponses=[(r"check-a", 0, "", ""), (r"check-b", 1, "", "")])
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)
    vus = _constats(moteur)
    fin = []
    moteur.verification_terminee.connect(lambda: fin.append(True))
    moteur.verifier_tout()
    assert vus == [("a", Etat.DEJA_FAIT), ("b", Etat.A_FAIRE)]
    assert fin == [True]
    # Ce que la page range : « a » faite à la main → en place ; « b » désinstallée → à faire.
    etat = {"p": {"etapes": {"a": "a_faire", "b": "en_place"}}}
    for eid, e in vus:
        etat = ep.appliquer(etat, "p", {eid: ep.valeur_rangee(e)})
    assert etat["p"]["etapes"] == {"a": "en_place", "b": "a_faire"}


def test_verifier_une_etape_ne_signale_pas_la_fin_de_tout_verifier():
    a = Etape("a", "A", "e", check="check-a")
    moteur = _moteur(Parcours("p", "P", "d", (a,)), _SshSync())
    fin = []
    moteur.verification_terminee.connect(lambda: fin.append(True))
    moteur.verifier("a")
    assert moteur.etat("a") == Etat.DEJA_FAIT
    assert fin == []


def test_sudo_refuse_n_est_pas_un_constat():
    """« À faire » faute de mot de passe : rien n'a été vérifié, l'état rangé
    (« en place » peut-être) ne doit pas changer."""
    a = Etape("a", "A", "e", check="sudo test -f /x", commandes=(Commande("sudo touch /x"),))
    moteur = _moteur(Parcours("p", "P", "d", (a,)), _SshSync(), user="yannis", sudo=None)
    vus = _constats(moteur)
    moteur.executer("a")
    assert moteur.etat("a") == Etat.A_FAIRE
    assert vus == []


def test_cible_absente_n_est_pas_un_constat():
    a = Etape("a", "A", "e", cible="replica", check="check-a")
    moteur = _moteur(Parcours("p", "P", "d", (a,)), {"primaire": _SshSync()})
    vus = _constats(moteur)
    moteur.verifier_tout()
    assert moteur.etat("a") == Etat.A_FAIRE
    assert vus == []


def test_amorcer_reprend_les_declarations_seulement():
    m = Etape("m", "À la main", "e", type="manuelle")
    o = Etape("o", "Facultative", "e", optionnelle=True, check="check-o")
    a = Etape("a", "A", "e", check="check-a")
    moteur = _moteur(Parcours("p", "P", "d", (m, o, a)), _SshSync())
    changes = []
    moteur.etat_change.connect(lambda eid, etat: changes.append(eid))
    progression = []
    moteur.progression.connect(lambda fait, total: progression.append((fait, total)))
    moteur.amorcer({"m": Etat.COCHEE, "o": Etat.PASSEE, "a": Etat.DEJA_FAIT})
    assert moteur.etat("m") == Etat.COCHEE
    assert moteur.etat("o") == Etat.PASSEE
    assert moteur.etat("a") == Etat.NON_VERIFIEE      # « en place » : à revérifier
    assert changes == []                               # pas un nouveau constat
    assert progression == [(1, 3)]


def test_amorcer_ne_remplace_pas_un_constat_de_la_session():
    m = Etape("m", "À la main", "e", type="manuelle")
    moteur = _moteur(Parcours("p", "P", "d", (m,)), _SshSync())
    moteur.cocher_manuelle("m", False)
    moteur.marquer_echouee("m")
    moteur.amorcer({"m": Etat.COCHEE})
    assert moteur.etat("m") == Etat.ECHOUEE


def test_manuelle_cochee_amorcee_satisfait_son_requiert():
    """Une étape à la main SANS check, cochée lors d'une session précédente :
    rien ne peut la revérifier, la coche rangée tient lieu de preuve."""
    m = Etape("m", "À la main", "e", type="manuelle")
    b = Etape("b", "B", "e", requiert=("m",), commandes=(Commande("echo b"),))
    ssh = _SshSync()
    moteur = _moteur(Parcours("p", "P", "d", (m, b)), ssh)
    moteur.amorcer({"m": Etat.COCHEE})
    moteur.executer("b")
    assert moteur.etat("b") == Etat.REUSSIE


def test_prerequis_en_place_range_est_revérifie_avant_d_agir():
    """Le souvenir « en place » n'est jamais repris : le prérequis est sondé."""
    a = Etape("a", "A", "e", check="check-a")
    b = Etape("b", "B", "e", requiert=("a",), commandes=(Commande("echo b"),))
    ssh = _SshSync(reponses=[(r"check-a", 1, "", "")])
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)
    moteur.amorcer({"a": ep.etat_depuis_valeur(ep.EN_PLACE)})
    moteur.executer("b")
    assert any("check-a" in cmd for cmd, _inp in ssh.executees)
    assert moteur.etat("b") == Etat.A_FAIRE
    assert not any(cmd == "echo b" for cmd, _inp in ssh.executees)
