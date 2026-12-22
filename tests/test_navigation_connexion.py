"""Navigation vers les pages qui nécessitent la connexion SSH principale."""

from types import SimpleNamespace

import ui.main_window as main_window
from ui.main_window import MainWindow


class _BoiteConnexionFactice:
    Question = object()
    AcceptRole = object()
    RejectRole = object()
    accepter = False

    def __init__(self, _parent):
        self._oui = None
        self._bouton_clique = None

    def setWindowTitle(self, _titre):
        pass

    def setIcon(self, _icone):
        pass

    def setText(self, _texte):
        pass

    def setInformativeText(self, _texte):
        pass

    def addButton(self, _texte, role):
        bouton = object()
        if role is self.AcceptRole:
            self._oui = bouton
        return bouton

    def setDefaultButton(self, _bouton):
        pass

    def exec(self):
        self._bouton_clique = self._oui if self.accepter else object()

    def clickedButton(self):
        return self._bouton_clique


def _fenetre(etat="déconnecté", connexion_reussie=True):
    appels = []
    return SimpleNamespace(
        _ssh_state=etat,
        request_connect=lambda: appels.append(True) or connexion_reussie,
    ), appels


def test_page_locale_ne_propose_pas_de_connexion(monkeypatch):
    fenetre, appels = _fenetre()
    monkeypatch.setattr(
        main_window,
        "QMessageBox",
        lambda *_args: (_ for _ in ()).throw(AssertionError("dialogue inattendu")),
    )

    MainWindow._proposer_connexion(fenetre, "accueil")
    assert appels == []


def test_non_nempeche_pas_la_navigation_et_ne_connecte_pas(monkeypatch):
    fenetre, appels = _fenetre()
    _BoiteConnexionFactice.accepter = False
    monkeypatch.setattr(main_window, "QMessageBox", _BoiteConnexionFactice)

    assert MainWindow._proposer_connexion(fenetre, "dashboard") is None
    assert appels == []


def test_oui_lance_la_connexion(monkeypatch):
    fenetre, appels = _fenetre()
    _BoiteConnexionFactice.accepter = True
    monkeypatch.setattr(main_window, "QMessageBox", _BoiteConnexionFactice)

    MainWindow._proposer_connexion(fenetre, "dashboard")
    assert appels == [True]


def test_connexion_deja_en_cours_ne_redemande_rien(monkeypatch):
    fenetre, appels = _fenetre(etat="connexion")
    monkeypatch.setattr(
        main_window,
        "QMessageBox",
        lambda *_args: (_ for _ in ()).throw(AssertionError("dialogue inattendu")),
    )

    MainWindow._proposer_connexion(fenetre, "dashboard")
    assert appels == []
