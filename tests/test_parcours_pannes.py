"""Une panne n'est jamais un constat (relecture du 24/12/2026) — sans widgets.

Connexion perdue ou délai dépassé (code -1), code 255 de ssh, mot de passe sudo
refusé : ni « non concernée », ni « à faire », aucun `etat_constate`, donc rien
de rangé sur le serveur. « Tout vérifier » s'arrête à la première panne.
Aussi : « Passer » gardé par « Vérifier », manuelle avec check, phases
d'« Arrêter ».
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from conftest import StreamHandleFactice
from core import etat_parcours as ep
from core.parcours import Commande, DeroulementParcours, Etape, Etat, Parcours
from core.ssh import CommandResult
from test_parcours import _Config, _SshSync

_app = QCoreApplication.instance() or QCoreApplication([])

PERTE = (-1, "", "connexion au serveur perdue")
DELAI = (-1, "", "Pas de réponse du serveur depuis 30 s. La commande continue peut-être.")
REFUS_SUDO = (1, "", "Sorry, try again.\nsudo: 1 incorrect password attempt")


def _moteur(etapes, ssh, *, user="root", sudo="secret"):
    return DeroulementParcours(Parcours("p", "P", "d", tuple(etapes)), ssh, _Config(),
                               user=user, host="srv", actions={},
                               demander_sudo=lambda *_a: sudo)


def _suivre(moteur):
    vus = {"constats": [], "sorties": [], "fin": [], "interrompue": []}
    moteur.etat_constate.connect(lambda eid, e: vus["constats"].append((eid, e)))
    moteur.sortie.connect(lambda eid, t: vus["sorties"].append(t))
    moteur.verification_terminee.connect(lambda: vus["fin"].append(True))
    moteur.verification_interrompue.connect(lambda m: vus["interrompue"].append(m))
    return vus


def _ssh(regle, reponse, *autres):
    code, out, err = reponse
    return _SshSync(reponses=[(regle, code, out, err), *autres])


# ------------------------------------------------------------- motif
def test_motif_technique():
    m = DeroulementParcours.motif_technique
    assert m(CommandResult(*PERTE, 0.0), "x") == "connexion au serveur perdue"
    assert m(CommandResult(*DELAI, 0.0), "x") == "pas de réponse du serveur dans le délai"
    assert m(CommandResult(255, "", "", 0.0), "x") == "connexion au serveur perdue"
    assert m(CommandResult(*REFUS_SUDO, 0.0), "sudo -S -p '' test -f /x") == (
        "mot de passe sudo refusé ou non fourni")
    # Un « Sorry » sans sudo -S dans la commande n'est pas un refus de sudo.
    assert m(CommandResult(*REFUS_SUDO, 0.0), "psql -c x") == ""
    assert m(CommandResult(1, "", "", 0.0), "x") == ""
    assert m(CommandResult(0, "", "", 0.0), "x") == ""


# ------------------------------------------------------------- vérifier
def test_coupure_sur_la_condition_ne_rend_pas_non_concernee():
    a = Etape("a", "A", "e", condition="cond-a", check="check-a")
    moteur = _moteur([a], _ssh("cond-a", PERTE))
    vus = _suivre(moteur)
    moteur.verifier("a")
    assert moteur.etat("a") == Etat.NON_VERIFIEE
    assert vus["constats"] == []
    assert "Vérification impossible : connexion au serveur perdue." in vus["sorties"]


def test_coupure_sur_le_check_ne_rend_pas_a_faire():
    a = Etape("a", "A", "e", check="check-a")
    moteur = _moteur([a], _ssh("check-a", DELAI))
    vus = _suivre(moteur)
    moteur.verifier("a")
    assert moteur.etat("a") == Etat.NON_VERIFIEE and vus["constats"] == []


def test_coupure_garde_l_etat_precedent_de_la_session():
    a = Etape("a", "A", "e", check="check-a")
    ssh = _SshSync(reponses=[("check-a", 0, "", "")])
    moteur = _moteur([a], ssh)
    moteur.verifier("a")
    assert moteur.etat("a") == Etat.DEJA_FAIT
    ssh._reponses = [("check-a", -1, "", "connexion au serveur perdue")]
    vus = _suivre(moteur)
    moteur.verifier("a")
    assert moteur.etat("a") == Etat.DEJA_FAIT and vus["constats"] == []


def test_tout_verifier_s_arrete_a_la_premiere_coupure():
    a = Etape("a", "A", "e", check="check-a")
    b = Etape("b", "B", "e", check="check-b")
    c = Etape("c", "C", "e", check="check-c")
    ssh = _SshSync(reponses=[("check-a", 0, "", ""), ("check-b", *PERTE)])
    moteur = _moteur([a, b, c], ssh)
    vus = _suivre(moteur)
    moteur.verifier_tout()
    assert vus["constats"] == [("a", Etat.DEJA_FAIT)]       # seulement l'avant-panne
    assert vus["interrompue"] == ["connexion au serveur perdue"] and vus["fin"] == []
    assert moteur.etat("b") == Etat.NON_VERIFIEE and moteur.etat("c") == Etat.NON_VERIFIEE
    assert not any("check-c" in cmd for cmd, _i in ssh.executees)


def test_sudo_refuse_pendant_tout_verifier_ne_constate_rien():
    a = Etape("a", "A", "e", check="sudo test -f /a")
    b = Etape("b", "B", "e", check="sudo test -f /b")
    moteur = _moteur([a, b], _ssh(r"test -f", REFUS_SUDO), user="yannis", sudo="faux")
    vus = _suivre(moteur)
    moteur.verifier_tout()
    assert vus["constats"] == []
    assert vus["interrompue"] == ["mot de passe sudo refusé ou non fourni"]
    assert moteur.etat("a") == Etat.NON_VERIFIEE


def test_etat_range_intact_apres_une_coupure():
    """Ce que la page range vient des constats seuls : aucun, rien ne bouge."""
    a = Etape("a", "A", "e", check="check-a")
    moteur = _moteur([a], _ssh("check-a", PERTE))
    vus = _suivre(moteur)
    moteur.verifier_tout()
    etat = {"p": {"etapes": {"a": "en_place"}}}
    for eid, e in vus["constats"]:
        etat = ep.appliquer(etat, "p", {eid: ep.valeur_rangee(e)})
    assert etat == {"p": {"etapes": {"a": "en_place"}}}
    assert ep.bilan_interruption(vus["interrompue"][0]) == (
        "Vérification interrompue : connexion au serveur perdue. "
        "Rien n'a été modifié pour les étapes non vérifiées.")


# ------------------------------------------------------------- exécuter
def test_coupure_pendant_l_execution_est_un_echec_non_constate():
    a = Etape("a", "A", "e", check="check-a", commandes=(Commande("fait-a"),))
    moteur = _moteur([a], _SshSync(reponses=[("check-a", 1, "", ""), ("fait-a", *PERTE)]))
    vus = _suivre(moteur)
    moteur.executer("a")
    assert moteur.etat("a") == Etat.ECHOUEE
    assert vus["constats"] == [("a", Etat.EN_COURS)]
    assert "Interrompue : connexion au serveur perdue." in vus["sorties"]


def test_coupure_sur_la_verification_apres_execution():
    a = Etape("a", "A", "e", commandes=(Commande("fait-a"),), verification="verif-a")
    moteur = _moteur([a], _SshSync(reponses=[("verif-a", *PERTE)]))
    vus = _suivre(moteur)
    moteur.executer("a")
    assert moteur.etat("a") == Etat.ECHOUEE
    assert (("a", Etat.ECHOUEE) not in vus["constats"]
            and ("a", Etat.REUSSIE) not in vus["constats"])
    assert "Vérification impossible : connexion au serveur perdue." in vus["sorties"]


def test_coupure_sur_la_condition_pendant_l_execution():
    a = Etape("a", "A", "e", condition="cond-a", commandes=(Commande("fait-a"),))
    moteur = _moteur([a], _ssh("cond-a", PERTE))
    vus = _suivre(moteur)
    moteur.executer("a")
    assert moteur.etat("a") == Etat.ECHOUEE                 # pas « non concernée »
    assert ("a", Etat.NON_CONCERNEE) not in vus["constats"]


def test_echec_ordinaire_reste_un_constat():
    a = Etape("a", "A", "e", commandes=(Commande("fait-a"),))
    moteur = _moteur([a], _SshSync(reponses=[("fait-a", 2, "", "erreur")]))
    vus = _suivre(moteur)
    moteur.executer("a")
    assert vus["constats"][-1] == ("a", Etat.ECHOUEE)


# ------------------------------------------------------------- passer
def test_verifier_garde_une_etape_passee_si_le_check_est_negatif():
    a = Etape("a", "A", "e", check="check-a", optionnelle=True)
    ssh = _SshSync(reponses=[("check-a", 1, "", "")])
    moteur = _moteur([a], ssh)
    moteur.amorcer({"a": Etat.PASSEE})
    vus = _suivre(moteur)
    moteur.verifier_tout()
    assert moteur.etat("a") == Etat.PASSEE and vus["constats"] == []
    # Check positif : l'étape est bel et bien en place.
    ssh._reponses = [("check-a", 0, "", "")]
    moteur.verifier("a")
    assert moteur.etat("a") == Etat.DEJA_FAIT


def test_etape_passee_sans_check_reste_passee():
    a = Etape("a", "A", "e", commandes=(Commande("x"),), optionnelle=True)
    moteur = _moteur([a], _SshSync())
    moteur.passer("a")
    moteur.verifier_tout()
    assert moteur.etat("a") == Etat.PASSEE


# ------------------------------------------------------------- manuelle + check
def test_manuelle_avec_check_n_est_pas_reprise_cochee():
    avec = Etape("avec", "Avec", "e", type="manuelle", check="check-m")
    sans = Etape("sans", "Sans", "e", type="manuelle")
    ssh = _SshSync(reponses=[("check-m", 1, "", "")])
    moteur = _moteur([avec, sans], ssh)
    moteur.amorcer({"avec": Etat.COCHEE, "sans": Etat.COCHEE})
    assert moteur.etat("avec") == Etat.NON_VERIFIEE         # le check fera foi
    assert moteur.etat("sans") == Etat.COCHEE
    moteur.verifier("avec")
    assert moteur.etat("avec") == Etat.A_FAIRE
    ssh._reponses = [("check-m", 0, "", "")]
    moteur.verifier("avec")
    assert moteur.etat("avec") == Etat.DEJA_FAIT


# ------------------------------------------------------------- arrêter
class _SshPilote:
    def __init__(self):
        self.flux: list[StreamHandleFactice] = []
        self.attente = []

    def stream(self, cmd, input_data=None, interactif=False):
        self.flux.append(StreamHandleFactice())
        return self.flux[-1]

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        self.attente.append((cmd, on_done))


def test_arreter_grise_pendant_sondes_et_verification_finale():
    a = Etape("a", "A", "e", check="check-a", commandes=(Commande("un"),),
              verification="verif-a")
    ssh = _SshPilote()
    moteur = _moteur([a], ssh)
    moteur.executer("a")
    assert moteur.etape_en_execution() == "a"
    assert moteur.etat_arret("a") == DeroulementParcours.ARRET_VERIFICATION  # check en cours
    assert not moteur.arreter("a")
    ssh.attente.pop(0)[1](CommandResult(1, "", "", 0.0))    # check négatif → commandes
    assert moteur.etat_arret("a") == DeroulementParcours.ARRET_POSSIBLE
    ssh.flux[0].finished.emit(0)                            # → vérification finale
    assert moteur.etat_arret("a") == DeroulementParcours.ARRET_VERIFICATION
    ssh.attente.pop(0)[1](CommandResult(0, "", "", 0.0))
    assert moteur.etat("a") == Etat.REUSSIE
    assert moteur.etape_en_execution() is None and moteur.etat_arret("a") == ""


def test_commande_sur_stdin_arret_sans_coupure():
    a = Etape("a", "A", "e", commandes=(Commande("sudo apt-get upgrade -y"),))
    moteur = _moteur([a], _SshPilote(), user="yannis")
    moteur.executer("a")
    assert moteur.etat_arret("a") == DeroulementParcours.ARRET_SANS_COUPURE
    assert moteur.peut_arreter("a")
