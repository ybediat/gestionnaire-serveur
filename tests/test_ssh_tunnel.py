"""tests/test_ssh_tunnel.py — tests unitaires pour l'extraction de ports et la gestion des tunnels SSH."""
import socket
import time
from core.docker_api import extract_web_ports
from core.ssh import FakeSshService
from core.ssh_tunnel import SshTunnel, SshTunnelManager, find_free_local_port


def test_extract_web_ports():
    ports_str = "0.0.0.0:8080->80/tcp, :::8080->80/tcp"
    res = extract_web_ports(ports_str)
    assert res == [(8080, 80)]

    ports_str_multiple = "0.0.0.0:9000->9000/tcp, 0.0.0.0:9001->9001/tcp"
    res_mult = extract_web_ports(ports_str_multiple)
    assert res_mult == [(9000, 9000), (9001, 9001)]

    assert extract_web_ports("80/tcp") == []
    assert extract_web_ports("") == []

    # Plages de ports (Docker regroupe les ports consécutifs) + IPv6 [::]
    ports_str_plage = (
        "0.0.0.0:80-81->80-81/tcp, [::]:80-81->80-81/tcp, "
        "0.0.0.0:443->443/tcp, [::]:443->443/tcp"
    )
    assert extract_web_ports(ports_str_plage) == [(80, 80), (81, 81), (443, 443)]


def test_find_free_local_port():
    port = find_free_local_port(0)
    assert port > 0

    # Créer un socket et écouter pour occuper un port
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    busy_port = s.getsockname()[1]

    # Demander le port occupé doit en retourner un autre libre
    new_port = find_free_local_port(busy_port)
    assert new_port != busy_port
    assert new_port > 0
    s.close()


def test_fake_ssh_service_tunnel():
    service = FakeSshService()
    service.connect_to("localhost", 22, "test")

    container_name = "portainer_test"
    local_port = service.start_tunnel(container_name, 9000)
    assert local_port is not None
    assert service.is_tunnel_active(container_name)
    assert service.get_active_tunnel_port(container_name) == local_port

    # Arrêt du tunnel
    stopped = service.stop_tunnel(container_name)
    assert stopped is True
    assert not service.is_tunnel_active(container_name)

    # Re-démarrage puis stop_all_tunnels
    service.start_tunnel(container_name, 9000)
    service.stop_all_tunnels()
    assert not service.is_tunnel_active(container_name)


class _TransportSessionMorte:
    """Simule un transport Paramiko dont la session SSH est déjà inactive.

    Reproduit le cas constaté le 25/08/2026 : le tunnel garde une référence
    au transport capturé à sa création, qui peut mourir en arrière-plan
    (veille, coupure réseau) pendant que le tunnel continue d'accepter des
    connexions locales (ex. un onglet NPM qui sondage périodiquement).
    """

    def __init__(self):
        self.open_channel_calls = 0

    def is_active(self):
        return False

    def open_channel(self, *args, **kwargs):
        self.open_channel_calls += 1
        raise AssertionError("open_channel ne doit pas être appelé si is_active() est False")


def test_tunnel_reel_s_arrete_si_session_ssh_morte():
    transport = _TransportSessionMorte()
    local_port = find_free_local_port(0)
    tunnel = SshTunnel(transport, local_port, 81)
    assert tunnel.start()

    # Une connexion locale (ex. requête du navigateur vers l'admin NPM) doit
    # faire retomber le tunnel en inactif, pas boucler sur des échecs.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(("127.0.0.1", local_port))

    deadline = time.time() + 2
    while tunnel.active and time.time() < deadline:
        time.sleep(0.05)

    assert not tunnel.active
    assert transport.open_channel_calls == 0

    tunnel.stop()
