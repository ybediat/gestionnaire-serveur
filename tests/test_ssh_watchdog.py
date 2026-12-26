"""Tests du filet de connexion `SshService._verifier_connexion_vivante`
(watchdog léger ajouté le 25/08/2026, sans reconnexion automatique) : une
session SSH morte en silence (veille du PC, coupure réseau) doit faire
retomber l'état à « déconnecté » plutôt que de laisser le service — et le
chip, et le mot de passe sudo mémorisé, et tout ce qui écoute `state_changed`
— croire indéfiniment qu'il est toujours connecté.

`_watchdog` est remplacé par une doublure : un vrai QTimer ne s'active pas
sans QCoreApplication (absente sous pytest, voir CLAUDE.md « pas de tests de
widgets Qt ») — `isActive()` y répondrait toujours False, rendant vaine toute
assertion dessus. Seule la logique de pilotage (start/stop appelés au bon
moment) est testée ici ; le déclenchement réel du QTimer est laissé au smoke
test (`--fake --smoke` ne le couvre pas, mais l'usage réel oui).
"""
from core.ssh import SshService


class _WatchdogFactice:
    def __init__(self):
        self.actif = False

    def start(self):
        self.actif = True

    def stop(self):
        self.actif = False


class _TransportInactif:
    def is_active(self):
        return False


class _ClientTransportMort:
    """Simule un SSHClient dont le transport a cessé de répondre."""

    def get_transport(self):
        return _TransportInactif()

    def close(self):
        pass


def test_verifier_connexion_vivante_deconnecte_si_transport_mort():
    service = SshService()
    service._watchdog = _WatchdogFactice()
    etats = []
    service.state_changed.connect(etats.append)

    service._client = _ClientTransportMort()
    service._connected = True
    service._watchdog.start()  # normalement déclenché par state_changed("connecté")

    service._verifier_connexion_vivante()

    assert etats == ["déconnecté"]
    assert service._connected is False
    # `disconnect()` a réémis state_changed("déconnecté"), que _piloter_watchdog
    # (câblé dans __init__) traduit par l'arrêt du timer — pas de boucle morte.
    assert service._watchdog.actif is False


def test_verifier_connexion_vivante_ne_fait_rien_si_deja_deconnecte():
    """Ne doit jamais appeler `disconnect()` quand il n'y a rien à faire —
    sinon chaque tick du timer réémettrait `state_changed("déconnecté")`
    même hors connexion."""
    service = SshService()
    service._watchdog = _WatchdogFactice()
    etats = []
    service.state_changed.connect(etats.append)

    assert service._connected is False
    service._verifier_connexion_vivante()

    assert etats == []


def test_piloter_watchdog_demarre_et_arrete_avec_l_etat():
    service = SshService()
    service._watchdog = _WatchdogFactice()

    service._piloter_watchdog("connecté")
    assert service._watchdog.actif is True

    service._piloter_watchdog("déconnecté")
    assert service._watchdog.actif is False

    service._piloter_watchdog("connecté")
    service._piloter_watchdog("erreur: hôte injoignable")
    assert service._watchdog.actif is False
