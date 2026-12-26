"""Files d'actions utilisateur indépendantes des widgets Qt."""

from collections import deque
from types import SimpleNamespace
from unittest.mock import patch

from modules.applications_v1 import ApplicationsV1Page
from modules.services import ServicesPage


def test_applications_execute_les_actions_docker_dans_l_ordre():
    appels = []
    callbacks = []
    rafraichissements = []
    page = SimpleNamespace(
        _action_docker_en_cours=False,
        _actions_docker=deque([
            ("docker stop web", "Arrêter", "Outil"),
            ("docker start web", "Démarrer", "Outil"),
        ]),
        _busy=False,
        _rafraichir_apres_lecture=False,
        _ssh=SimpleNamespace(
            run_async=lambda cmd, callback: (
                appels.append(cmd), callbacks.append(callback)
            )
        ),
        refresh=lambda: rafraichissements.append(True),
    )
    page._lancer_action_docker_suivante = lambda: (
        ApplicationsV1Page._lancer_action_docker_suivante(page)
    )

    page._lancer_action_docker_suivante()
    assert appels == ["docker stop web"]

    callbacks.pop(0)(SimpleNamespace(exit_code=0, stderr=""))
    assert appels == ["docker stop web", "docker start web"]
    assert not rafraichissements

    callbacks.pop(0)(SimpleNamespace(exit_code=0, stderr=""))
    assert rafraichissements == [True]


def test_services_conserve_le_geste_suivant_jusqu_a_la_fin_du_premier():
    lances = []
    page = SimpleNamespace(
        _busy=True,
        _operation_queue=deque(),
        _console=SimpleNamespace(set_running=lambda _running: None),
        _apply_busy_to_actions=lambda: None,
        _ssh=SimpleNamespace(is_connected=lambda: True),
    )

    ServicesPage._mettre_operation_en_file(page, lambda: lances.append("deuxième"))
    assert not lances
    assert len(page._operation_queue) == 1

    with patch("modules.services.QTimer.singleShot", side_effect=lambda _ms, fn: fn()):
        ServicesPage._end_op(page)

    assert lances == ["deuxième"]
    assert not page._operation_queue
