"""Régressions d'intégration de la page Dépannage avec le shell distant."""

from types import SimpleNamespace

import diagnostics
import modules.depannage as page_depannage


class _SshFactice:
    def __init__(self):
        self.commandes = []

    def run_async(self, commande, _callback, input_data=None):
        self.commandes.append((commande, input_data))


def _page():
    ssh = _SshFactice()
    services = SimpleNamespace(ssh=ssh, config={})
    return page_depannage.DepannagePage(services), ssh


def test_un_geste_reste_lie_au_conteneur_diagnostique(monkeypatch, qapp):
    page, ssh = _page()
    monkeypatch.setattr(page_depannage, "confirm_action", lambda *_a, **_k: True)
    monkeypatch.setattr(
        page_depannage, "preparer_sudo", lambda _p, commande, _s: (commande, None)
    )
    cible_diagnostiquee = diagnostics.jetons_shell(conteneur="ancien-conteneur")
    page._conteneur.setText("nouveau-conteneur")

    page._executer_geste(
        diagnostics.geste("redemarrer_conteneur"), cible_diagnostiquee
    )

    assert ssh.commandes == [("docker restart ancien-conteneur", None)]
    page.close()


def test_une_saisie_injectable_n_atteint_jamais_ssh(monkeypatch, qapp):
    page, ssh = _page()
    erreurs = []
    monkeypatch.setattr(
        page_depannage, "show_error", lambda _p, titre, detail: erreurs.append((titre, detail))
    )
    page._conteneur.setText("app; touch /tmp/injecte")

    page._executer_geste(diagnostics.geste("redemarrer_conteneur"))

    assert ssh.commandes == []
    assert erreurs and erreurs[0][0] == "Information invalide"
    page.close()
