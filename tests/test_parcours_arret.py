"""Exécution d'une étape : « Commande k sur n » et « Arrêter » (24/12/2026).

Moteur seul, sans widgets : les flux sont des doubles pilotés à la main (on
décide quand chaque commande se termine).
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from conftest import StreamHandleFactice
from core.parcours import Commande, DeroulementParcours, Etape, Etat, Parcours
from core.ssh import CommandResult
from test_parcours import _Config

_app = QCoreApplication.instance() or QCoreApplication([])


class _SshPilote:
    """`stream` rend un flux qui ne se termine que quand le test le dit."""

    def __init__(self):
        self.flux: list[StreamHandleFactice] = []
        self.commandes: list[str] = []

    def stream(self, cmd, input_data=None, interactif=False):
        self.commandes.append(cmd)
        handle = StreamHandleFactice()
        self.flux.append(handle)
        return handle

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        on_done(CommandResult(0, "", "", 0.0))


def _etape_trois_commandes(**kw) -> Etape:
    return Etape("e", "Trois commandes", "x", commandes=(
        Commande("echo un", legende="Prépare __DOSSIER__."),
        Commande("echo deux"),
        Commande("echo trois", legende="Termine."),
    ), **kw)


def _moteur(etape: Etape, ssh) -> DeroulementParcours:
    moteur = DeroulementParcours(Parcours("p", "P", "d", (etape,)), ssh, _Config(),
                                 user="root", host="srv", actions={})
    moteur.definir_jeton("__DOSSIER__", "/opt/stacks")
    return moteur


def _suivre(moteur):
    progression, sorties = [], []
    moteur.commande_progression.connect(lambda *a: progression.append(a))
    moteur.sortie.connect(lambda eid, t: sorties.append(t))
    return progression, sorties


def test_progression_emise_par_commande():
    ssh = _SshPilote()
    moteur = _moteur(_etape_trois_commandes(), ssh)
    progression, _sorties = _suivre(moteur)
    moteur.executer("e")
    assert progression == [("e", 1, 3, "Prépare /opt/stacks.")]   # légende substituée
    ssh.flux[0].finished.emit(0)
    ssh.flux[1].finished.emit(0)
    ssh.flux[2].finished.emit(0)
    assert progression == [("e", 1, 3, "Prépare /opt/stacks."), ("e", 2, 3, ""),
                           ("e", 3, 3, "Termine.")]
    assert moteur.etat("e") == Etat.REUSSIE


def test_arret_entre_deux_commandes():
    ssh = _SshPilote()
    moteur = _moteur(_etape_trois_commandes(), ssh)
    _progression, sorties = _suivre(moteur)
    moteur.executer("e")
    ssh.flux[0].finished.emit(0)                 # commande 2 lancée
    assert moteur.peut_arreter("e")
    assert moteur.arreter("e")
    assert ssh.flux[1]._stoppe                   # flux arrêté proprement (handle.stop)
    assert not moteur.peut_arreter("e")          # une seule demande
    assert moteur.etat("e") == Etat.EN_COURS     # en attendant la fin du flux
    ssh.flux[1].finished.emit(-1)                # le flux arrêté se termine
    assert moteur.etat("e") == Etat.ECHOUEE
    assert sorties[-1] == DeroulementParcours.MOTIF_ARRET
    assert len(ssh.flux) == 2                    # la commande 3 n'est jamais partie


def test_commande_finie_au_moment_de_l_arret_n_enchaine_pas():
    ssh = _SshPilote()
    moteur = _moteur(_etape_trois_commandes(), ssh)
    moteur.executer("e")
    moteur.arreter("e")
    ssh.flux[0].finished.emit(0)                 # la commande 1 avait fini
    assert moteur.etat("e") == Etat.ECHOUEE
    assert len(ssh.flux) == 1


def test_apres_un_arret_l_etape_se_relance_normalement():
    ssh = _SshPilote()
    moteur = _moteur(_etape_trois_commandes(), ssh)
    moteur.executer("e")
    moteur.arreter("e")
    ssh.flux[0].finished.emit(-1)
    moteur.executer("e")
    for rang in (1, 2, 3):
        ssh.flux[rang].finished.emit(0)
    assert moteur.etat("e") == Etat.REUSSIE


def test_etape_speciale_ne_s_arrete_pas():
    etape = Etape("s", "Spéciale", "x", type="speciale", action_id="longue")
    moteur = DeroulementParcours(Parcours("p", "P", "d", (etape,)), _SshPilote(), _Config(),
                                 user="root", host="srv", actions={"longue": lambda m, e: None})
    moteur.executer("s")
    assert moteur.etat("s") == Etat.EN_COURS
    assert not moteur.peut_arreter("s")
    assert not moteur.arreter("s")
    assert moteur.etat("s") == Etat.EN_COURS


def test_rien_a_arreter_hors_execution():
    moteur = _moteur(_etape_trois_commandes(), _SshPilote())
    assert not moteur.peut_arreter("e")
    assert not moteur.arreter("e")
    assert not moteur.arreter("inconnue")
