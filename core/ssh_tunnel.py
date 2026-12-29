"""core/ssh_tunnel.py — gestion des tunnels SSH locaux (ssh -L local_port:remote_host:remote_port).

Permet de rediriger un port local de la machine (127.0.0.1) vers un port distant du serveur
via la connexion SSH Paramiko active (ou un mini-serveur HTTP factice en mode --fake).
"""
from __future__ import annotations

import http.server
import socket
import socketserver
import threading
from typing import Dict, Optional

from core.journal import journal


def find_free_local_port(preferred_port: int, host: str = "127.0.0.1") -> int:
    """Vérifie si preferred_port est libre sur host. Sinon, retourne un port libre disponible."""
    if preferred_port > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex((host, preferred_port)) != 0:
                return preferred_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


class SshTunnel:
    """Tunnel TCP local vers un port distant via Paramiko transport."""

    def __init__(
        self,
        transport,
        local_port: int,
        remote_port: int,
        remote_host: str = "127.0.0.1",
    ):
        self.transport = transport
        self.local_port = local_port
        self.remote_port = remote_port
        self.remote_host = remote_host
        self._server_socket: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self.active = False

    def start(self) -> bool:
        """Démarre le serveur local d'écoute TCP dans un thread daemon."""
        try:
            self._server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server_socket.bind(("127.0.0.1", self.local_port))
            self._server_socket.listen(5)
            self._server_socket.settimeout(0.5)
            self.active = True

            self._thread = threading.Thread(target=self._listen_loop, daemon=True)
            self._thread.start()
            journal.info(
                f"Tunnel SSH démarré : 127.0.0.1:{self.local_port} -> {self.remote_host}:{self.remote_port}"
            )
            return True
        except Exception as exc:  # noqa: BLE001
            journal.err(
                f"Impossible de démarrer le tunnel sur le port local {self.local_port} : {exc}"
            )
            self.active = False
            return False

    def _listen_loop(self):
        # `finally` garantit que `active` retombe à False quel que soit le
        # motif de sortie de la boucle : sans ça, une session SSH morte (ou
        # tout autre arrêt non explicite) laisse `is_tunnel_active()` répondre
        # True indéfiniment, et rien ne dit à l'appelant qu'il doit relancer
        # le tunnel (constaté le 25/08/2026 : boucle de « SSH session not
        # active » à chaque requête du navigateur vers l'admin NPM, 127.0.0.1:81).
        try:
            while not self._stop_event.is_set():
                try:
                    client_sock, addr = self._server_socket.accept()
                except socket.timeout:
                    continue
                except Exception:  # noqa: BLE001
                    break

                if self._stop_event.is_set():
                    client_sock.close()
                    break

                if not self.transport.is_active():
                    # Le transport capturé à la création du tunnel est mort
                    # (session SSH perdue) : continuer à accepter ne ferait
                    # que répéter cet échec à chaque connexion entrante. On
                    # le signale une seule fois et on arrête le tunnel plutôt
                    # que de boucler dessus.
                    journal.err(
                        f"Tunnel SSH interrompu (session SSH inactive) : "
                        f"127.0.0.1:{self.local_port} -> {self.remote_host}:{self.remote_port}. "
                        "Relancez la redirection depuis le tableau de bord."
                    )
                    client_sock.close()
                    break

                try:
                    chan = self.transport.open_channel(
                        "direct-tcpip",
                        (self.remote_host, self.remote_port),
                        client_sock.getpeername(),
                    )
                except Exception as exc:  # noqa: BLE001
                    # Code 2 : sshd n'a pas pu joindre ce port sur le serveur.
                    raison = (f"rien ne répond sur le port {self.remote_port} du serveur "
                              "(service arrêté ou encore en démarrage ?)"
                              if getattr(exc, "code", None) == 2 else str(exc))
                    journal.err(f"Tunnel SSH vers {self.remote_host}:{self.remote_port} : {raison}")
                    client_sock.close()
                    continue

                if chan is None:
                    client_sock.close()
                    continue

                threading.Thread(
                    target=self._forward_loop,
                    args=(client_sock, chan),
                    daemon=True,
                ).start()
        finally:
            self.active = False
            if self._server_socket:
                try:
                    self._server_socket.close()
                except Exception:  # noqa: BLE001
                    pass

    def _forward_loop(self, client_sock, chan):
        def forward(src, dst):
            try:
                while not self._stop_event.is_set():
                    data = src.recv(4096)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:  # noqa: BLE001
                pass
            finally:
                # `shutdown` AVANT `close` : l'autre sens est bloqué dans `recv`
                # sur cette même prise, et un simple `close` ne le réveille pas
                # sous Linux. Le navigateur attendait alors une fin de page qui
                # ne venait jamais (25/12/2026).
                try:
                    client_sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                for bout in (src, dst):
                    try:
                        bout.close()
                    except Exception:  # noqa: BLE001
                        pass

        t1 = threading.Thread(target=forward, args=(client_sock, chan), daemon=True)
        t2 = threading.Thread(target=forward, args=(chan, client_sock), daemon=True)
        t1.start()
        t2.start()

    def stop(self):
        """Arrête le tunnel et ferme le socket d'écoute."""
        self._stop_event.set()
        self.active = False
        if self._server_socket:
            try:
                self._server_socket.close()
            except Exception:  # noqa: BLE001
                pass
        journal.info(f"Tunnel SSH fermé : port local {self.local_port}")


class FakeSshTunnel:
    """Tunnel factice pour le mode simulation --fake : lance un mini-serveur HTTP local."""

    def __init__(self, local_port: int, remote_port: int, container_name: str = ""):
        self.local_port = local_port
        self.remote_port = remote_port
        self.container_name = container_name
        self.active = False
        self._httpd = None
        self._thread = None

    def start(self) -> bool:
        try:
            container = self.container_name or "conteneur"
            port_rem = self.remote_port
            html_content = (
                f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{container}</title>"
                f"<style>body {{ font-family: sans-serif; background: #0f172a; color: #f8fafc; padding: 2rem; text-align: center; }}"
                f"h1 {{ color: #38bdf8; }} .card {{ background: #1e293b; padding: 2rem; border-radius: 8px; display: inline-block; margin-top: 2rem; }}</style></head>"
                f"<body><h1>Simulation Tunnel SSH — {container}</h1>"
                f"<div class='card'><p>Interface web factice pour <strong>{container}</strong> (port distant {port_rem}).</p>"
                f"<p>Tunnel local actif sur <code>http://localhost:{self.local_port}</code></p></div></body></html>"
            ).encode("utf-8")

            class CustomHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_content)))
                    self.end_headers()
                    self.wfile.write(html_content)

                def log_message(self, format, *args):
                    pass

            class ReuseServer(socketserver.TCPServer):
                allow_reuse_address = True

            self._httpd = ReuseServer(("127.0.0.1", self.local_port), CustomHandler)
            self.active = True
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
            self._thread.start()
            journal.info(
                f"Tunnel factice démarré : 127.0.0.1:{self.local_port} (simule {container}:{port_rem})"
            )
            return True
        except Exception as exc:  # noqa: BLE001
            journal.err(f"Échec démarrage tunnel factice port {self.local_port} : {exc}")
            self.active = False
            return False

    def stop(self):
        self.active = False
        if self._httpd:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        journal.info(f"Tunnel factice fermé : port local {self.local_port}")


class SshTunnelManager:
    """Gestionnaire de tunnels SSH indexés par nom de conteneur."""

    def __init__(self):
        self._tunnels: Dict[str, SshTunnel | FakeSshTunnel] = {}

    def is_active(self, container_name: str) -> bool:
        tunnel = self._tunnels.get(container_name)
        return tunnel is not None and tunnel.active

    def get_local_port(self, container_name: str) -> Optional[int]:
        tunnel = self._tunnels.get(container_name)
        if tunnel and tunnel.active:
            return tunnel.local_port
        return None

    def add_tunnel(self, container_name: str, tunnel: SshTunnel | FakeSshTunnel):
        self.stop_tunnel(container_name)
        self._tunnels[container_name] = tunnel

    def stop_tunnel(self, container_name: str) -> bool:
        tunnel = self._tunnels.pop(container_name, None)
        if tunnel:
            tunnel.stop()
            return True
        return False

    def stop_all(self):
        for name in list(self._tunnels.keys()):
            self.stop_tunnel(name)
