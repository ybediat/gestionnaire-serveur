"""Fin d'un flux : le lecteur doit être détruit dans le thread de l'interface.

Le 28/11/2026, l'appli s'est figée sans aucun message : le thread d'un flux
détruisait son lecteur (classe Python) en tenant un verrou Qt et en attendant
le GIL, pendant que l'interface tenait le GIL et attendait ce verrou. Le
correctif rattache le lecteur au thread de l'interface juste avant `done`.

Pas de widget : on fait tourner le lecteur factice dans un vrai QThread et on
regarde à quel thread il appartient au moment où `done` arrive.
"""
import threading
import time

from PySide6.QtCore import QCoreApplication, QThread

from core import ssh
from core.ssh import _FakeStreamReader, _StreamReader


def _executer_lecteur(lecteur, delai_max=5.0):
    """Lance `lecteur.run` dans un QThread et pompe les événements jusqu'à la fin."""
    app = QCoreApplication.instance()
    thread = QThread()
    lecteur.moveToThread(thread)
    vu = {}

    def sur_fin(code):
        # Une fonction connectée sans objet de contexte s'exécute dans le
        # thread de l'objet qui émet (PySide6) : celui du flux si le lecteur
        # n'a pas été rattaché, celui de l'interface sinon. Dans les deux cas,
        # on note à quel thread le lecteur appartient au moment de `done`.
        vu["code"] = code
        vu["thread_du_lecteur"] = lecteur.thread()

    lecteur.done.connect(sur_fin)
    thread.started.connect(lecteur.run)
    lecteur.done.connect(thread.quit)
    thread.start()
    try:
        fin = time.monotonic() + delai_max
        while "code" not in vu and time.monotonic() < fin:
            app.processEvents()
            time.sleep(0.01)
    finally:
        # Joindre le thread hors boucle Qt (voir CLAUDE.md).
        thread.quit()
        thread.wait(2000)
    return vu, app


def test_lecteur_factice_rendu_a_l_interface_avant_done():
    lecteur = _FakeStreamReader(["a", "b"], False, 0, threading.Event())
    vu, app = _executer_lecteur(lecteur)
    assert vu["code"] == 0
    assert vu["thread_du_lecteur"] is app.thread()


def test_lecteur_factice_arrete_rendu_aussi():
    """Chemin « arrêt demandé » : même rattachement avant `done(-1)`."""
    arret = threading.Event()
    arret.set()
    lecteur = _FakeStreamReader(["a"], False, 0, arret)
    vu, app = _executer_lecteur(lecteur)
    assert vu["code"] == -1
    assert vu["thread_du_lecteur"] is app.thread()


class _CanalFactice:
    """Imite le strict nécessaire d'un canal paramiko pour `_StreamReader.run`.

    Une ligne, puis fin de flux (EOF), code de sortie 0 : la commande la plus
    simple qui soit, sans réseau.
    """

    def __init__(self):
        self._morceaux = [b"bonjour\n", b""]

    def settimeout(self, _delai):
        pass

    def recv(self, _taille):
        return self._morceaux.pop(0) if self._morceaux else b""

    def recv_stderr_ready(self):
        return False

    def recv_ready(self):
        return False

    def exit_status_ready(self):
        return not self._morceaux

    def recv_exit_status(self):
        return 0


def test_vrai_lecteur_rendu_a_l_interface_avant_done():
    """Le vrai lecteur, sur un canal imité : même rattachement que le factice."""
    lecteur = _StreamReader(_CanalFactice(), threading.Event())
    lignes = []
    lecteur.line.connect(lignes.append)
    vu, app = _executer_lecteur(lecteur)
    assert vu["code"] == 0
    assert vu["thread_du_lecteur"] is app.thread()


def test_rattachement_sans_application_ne_plante_pas(monkeypatch):
    """Sans QCoreApplication (script isolé), la fonction ne fait rien."""
    monkeypatch.setattr(ssh.QCoreApplication, "instance", staticmethod(lambda: None))
    ssh._rendre_au_thread_principal(_FakeStreamReader([], False, 0, threading.Event()))
