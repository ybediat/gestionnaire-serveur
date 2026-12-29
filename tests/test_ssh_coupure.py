"""Coupure de la connexion SSH (constatée sur un serveur de test le 21/12/2026).

La cause : une « fin de flux » envoyée sur un canal déjà fermé, que le serveur
sanctionne en coupant toute la connexion. Ces tests vérifient l'ordre des
messages, puis la réaction de l'appli quand la connexion tombe malgré tout.
"""
import socket

import paramiko
import pytest
from paramiko.common import (
    cMSG_CHANNEL_CLOSE, cMSG_CHANNEL_DATA, cMSG_CHANNEL_EOF, cMSG_CHANNEL_REQUEST,
)

from core.ssh import SshService, _TransportOrdonne, reconnexion_auto_permise


# ------------------------------------------------------- ordre des messages
@pytest.fixture
def transport():
    """Transport jamais démarré : seule la mise en forme des envois compte."""
    ici, en_face = socket.socketpair()
    t = _TransportOrdonne(ici)
    t.envoyes = []
    t.packetizer.send_message = lambda m: t.envoyes.append(m.asbytes())
    # Laisse passer les messages « utilisateur », comme après la négociation.
    t.active = True
    t.clear_to_send.set()
    yield t
    t.active = False
    ici.close()
    en_face.close()


def _message(genre: bytes, numero: int) -> paramiko.Message:
    m = paramiko.Message()
    m.add_byte(genre)
    m.add_int(numero)
    return m


def test_rien_ne_part_sur_un_canal_ferme(transport):
    transport._send_user_message(_message(cMSG_CHANNEL_CLOSE, 4))
    transport._send_user_message(_message(cMSG_CHANNEL_EOF, 4))     # la faute du 21/12
    transport._send_user_message(_message(cMSG_CHANNEL_DATA, 4))
    transport._send_user_message(_message(cMSG_CHANNEL_CLOSE, 4))
    assert [o[0] for o in transport.envoyes] == [cMSG_CHANNEL_CLOSE[0]]


def test_les_autres_messages_passent(transport):
    """Ordre normal, et canal voisin non touché par la fermeture du premier."""
    for genre, numero in ((cMSG_CHANNEL_REQUEST, 4), (cMSG_CHANNEL_EOF, 4),
                          (cMSG_CHANNEL_CLOSE, 4), (cMSG_CHANNEL_EOF, 5)):
        transport._send_user_message(_message(genre, numero))
    assert len(transport.envoyes) == 4


def test_un_numero_reutilise_redevient_valide(transport):
    transport._send_user_message(_message(cMSG_CHANNEL_CLOSE, 4))
    # Le serveur rouvre le canal 4 pour notre canal 9.
    canal = paramiko.Channel(9)
    canal._set_transport(transport)
    transport._channels.put(9, canal)
    m = paramiko.Message()
    for valeur in (9, 4, 1000, 1000):
        m.add_int(valeur)
    m.rewind()
    transport._parse_channel_open_success(m)
    assert canal.remote_chanid == 4
    transport._send_user_message(_message(cMSG_CHANNEL_EOF, 4))
    assert len(transport.envoyes) == 2


def test_motif_du_serveur_retenu(transport):
    assert "aucun motif" in transport.motif_coupure()
    m = paramiko.Message()
    m.add_int(2)
    m.add_string("ieof packet referred to nonexistent channel 4")
    m.add_string("")
    m.rewind()
    transport._parse_disconnect(m)
    assert "nonexistent channel 4" in transport.motif_coupure()


# ------------------------------------------------------ réaction de l'appli
class _TransportMort:
    def is_active(self):
        return False

    def motif_coupure(self):
        return "essai"


class _ClientMort:
    def __init__(self):
        self.lancees = []

    def get_transport(self):
        return _TransportMort()

    def exec_command(self, cmd, **_):
        self.lancees.append(cmd)

    def close(self):
        pass


def _service(client):
    service = SshService()
    service._client, service._connected = client, True
    etats, pertes = [], []
    service.state_changed.connect(etats.append)
    service.session_perdue.connect(lambda: pertes.append(1))
    return service, etats, pertes


def test_la_premiere_commande_revele_la_coupure_sans_partir():
    client = _ClientMort()
    service, etats, pertes = _service(client)
    resultat = service.run("uptime")
    assert resultat.exit_code == -1
    assert client.lancees == []          # jamais envoyée
    assert etats == ["déconnecté"] and pertes == [1]
    # Une seconde commande n'annonce pas la perte une deuxième fois.
    service.run("uptime")
    assert pertes == [1]


def test_un_echec_tardif_ne_coupe_pas_la_nouvelle_connexion():
    ancien = _ClientMort()
    service, etats, pertes = _service(_ClientMort())
    service._sur_perte_reperee(ancien)
    assert etats == [] and pertes == []


def test_deconnexion_demandee_n_est_pas_une_perte():
    service, etats, pertes = _service(_ClientMort())
    service.disconnect()
    assert etats == ["déconnecté"] and pertes == []


def test_reconnexion_automatique_limitee_en_nombre():
    assert reconnexion_auto_permise([], 10.0)
    assert reconnexion_auto_permise([10.0, 60.0], 90.0)
    assert not reconnexion_auto_permise([10.0, 60.0, 90.0], 100.0)   # ça retombe sans cesse
    assert reconnexion_auto_permise([10.0, 60.0, 90.0], 3600.0)      # incident distinct


def test_seule_une_panne_de_reseau_se_reessaie():
    from core.cles_ssh import CleLocaleInutilisable
    from core.ssh import CleHoteChangee, est_echec_reseau

    for exc in (TimeoutError("x"), ConnectionRefusedError(), EOFError(),
                paramiko.SSHException("Error reading SSH protocol banner")):
        assert est_echec_reseau(exc)
    for exc in (paramiko.AuthenticationException("x"), CleHoteChangee("h:22", "x"),
                CleLocaleInutilisable("x")):
        assert not est_echec_reseau(exc)


def test_session_refusee_par_sshd_est_reessayee(monkeypatch):
    """MaxSessions atteint : la commande n'est pas partie, on patiente."""
    import core.ssh as cs

    monkeypatch.setattr(cs.time, "sleep", lambda _s: None)

    class _Client:
        essais = 0

        def get_transport(self):
            return type("T", (), {"is_active": lambda _s: True})()

        def exec_command(self, _cmd, timeout=None):
            self.essais += 1
            if self.essais < 3:
                raise paramiko.ChannelException(2, "Connect failed")
            return "ouvert"

    client = _Client()
    assert SshService()._ouvrir_commande(client, "uptime", 60) == "ouvert"
    assert client.essais == 3


# ------------------------------------- changement de serveur (29/12/2026)
class _ClientVivant:
    """Client qui exécute tout : sert à vérifier qu'une commande N'EST PAS partie."""

    def __init__(self):
        self.lancees = []

    def get_transport(self):
        return None

    def exec_command(self, cmd, **_):
        self.lancees.append(cmd)
        raise RuntimeError("ne doit pas partir")

    def close(self):
        pass


def test_commande_en_file_ne_part_pas_sur_la_nouvelle_connexion(monkeypatch):
    """Mise en file sous l'ancien serveur, démarrée après la nouvelle connexion."""
    ancien, nouveau = _ClientMort(), _ClientVivant()
    service, etats, pertes = _service(nouveau)
    monkeypatch.setattr(service, "_est_mort", lambda c: False)
    resultat = service.run("uptime", _client_vise=ancien)
    assert resultat.exit_code == -1
    assert nouveau.lancees == []
    assert pertes == []               # la nouvelle connexion n'est pas « perdue »
    # Mise en file alors qu'aucune connexion n'existait : pas envoyée non plus.
    assert service.run("uptime", _client_vise=None).exit_code == -1
    assert nouveau.lancees == []
