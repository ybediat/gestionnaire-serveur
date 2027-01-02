"""core/parcours_fake.py — fake à état pour l'assistant d'installation (brique 12).

`FakeParcoursSsh` **enveloppe** un `FakeSshService` (composition — aucune
modification du socle `core/ssh.py`) pour rendre un parcours pleinement déroulable
en `--fake` :

* il tient un `set` de **marqueurs** (état simulé du serveur) ;
* une commande qui matche `FAKE_ETAT` **et réussit** pose son marqueur ;
* un `check`/`condition` qui matche `FAKE_CHECKS` renvoie exit 0 si le marqueur
  est posé, exit 1 sinon ;
* **tout le reste** (corps des sorties, commandes hors parcours) est délégué au
  `FakeSshService` standard et à sa table `FIXTURES`.

C'est ce qui rend la démo vivante : les pastilles passent d'orange à vert au fil de
l'exécution, et « Tout vérifier » relancé confirme (idempotence réellement testée).

Même API exacte que `SshService` / `FakeSshService` : la page ne voit aucune
différence, elle branche simplement cette enveloppe en mode simulation.
"""
from __future__ import annotations

import re

from PySide6.QtCore import QObject, QThreadPool, Signal

from core.journal import journal
from core.ssh import CommandResult, FakeSshService, _Runnable


class FakeParcoursSsh(QObject):
    """Service SSH factice « à état » pour un parcours donné (mode --fake)."""

    state_changed = Signal(str)
    _async_ready = Signal(object, object)   # (on_done, CommandResult)

    def __init__(self, fake_etat, fake_checks, config=None, fake_constats=None):
        super().__init__()
        self._inner = FakeSshService(config)
        self._inner.state_changed.connect(self.state_changed)
        self._pool = QThreadPool.globalInstance()
        self._async_ready.connect(self._deliver_async)

        # (regex compilée, marqueur)
        self._etat = [(re.compile(p), marqueur) for p, marqueur in fake_etat]
        self._checks = [(re.compile(p), marqueur) for p, marqueur in fake_checks]
        self._marqueurs: set[str] = set()
        # Lectures avant / après (`Etape.constat`) : sortie selon le marqueur.
        if fake_constats is None:
            from core.parcours import charger_fake_constats
            fake_constats = charger_fake_constats()
        self._constats = [(re.compile(p), m, sans, avec) for p, m, sans, avec in fake_constats]

    def _deliver_async(self, on_done, result):
        if on_done is not None:
            on_done(result)

    # ------------------------------------------------ délégations directes
    def connect_to(self, *args, **kwargs):
        self._inner.connect_to(*args, **kwargs)

    def disconnect(self):
        self._inner.disconnect()

    def is_connected(self) -> bool:
        return self._inner.is_connected()

    @property
    def supporte_interactif(self) -> bool:
        """Suit le service enveloppé (donc False : c'est un service factice)."""
        return self._inner.supporte_interactif

    def stream(self, cmd, input_data=None, interactif=False):
        """Comme `stream()` du service enveloppé, mais pose aussi le marqueur.

        `run()`/`run_async()` posent le marqueur `FAKE_ETAT` d'une commande qui
        réussit (voir plus bas) — sans ce même geste ici, une étape exécutée par
        le moteur via `stream()` (brique 12, `_exec_commandes`) resterait « à
        faire » après coup en `--fake` : le flux passe par le service enveloppé
        brut, qui ne connaît rien de cet état simulé.
        """
        handle = self._inner.stream(cmd, input_data, interactif)
        handle.finished.connect(lambda code, c=cmd: self._appliquer_etat(c, code))
        return handle

    def _appliquer_etat(self, cmd: str, code: int) -> None:
        if code != 0:
            return
        for rx, marqueur in self._etat:
            if rx.search(cmd):
                self._marqueurs.add(marqueur)
                break

    def sftp_get(self, *args, **kwargs):
        return self._inner.sftp_get(*args, **kwargs)

    def sftp_put(self, *args, **kwargs):
        return self._inner.sftp_put(*args, **kwargs)

    # Tunnels SSH : délégués tels quels au service factice enveloppé, pour que
    # le lien `tunnel:` d'un parcours (06/09/2026) s'exerce aussi en `--fake`.
    def start_tunnel(self, container_name, remote_port, preferred_local_port=None):
        return self._inner.start_tunnel(container_name, remote_port, preferred_local_port)

    def stop_tunnel(self, container_name) -> bool:
        return self._inner.stop_tunnel(container_name)

    def stop_all_tunnels(self) -> None:
        self._inner.stop_all_tunnels()

    def stop_all_streams(self) -> None:
        self._inner.stop_all_streams()

    def attendre_fin_des_flux(self, timeout_ms: int = 2000) -> None:
        self._inner.attendre_fin_des_flux(timeout_ms)

    def is_tunnel_active(self, container_name) -> bool:
        return self._inner.is_tunnel_active(container_name)

    def get_active_tunnel_port(self, container_name):
        return self._inner.get_active_tunnel_port(container_name)

    # ------------------------------------------------ exécution « à état »
    def run(self, cmd, timeout=60, input_data=None, resume=None) -> CommandResult:
        """Résout la commande contre l'état simulé, sinon délègue aux fixtures.

        `resume` (brique 70) ne change que la ligne de journal : il est relayé
        tel quel au service enveloppé, comme les autres paramètres.
        """
        # 0. Lecture avant / après : la sortie que donnerait le serveur simulé.
        for rx, marqueur, sans, avec in self._constats:
            if rx.search(cmd):
                journal.cmd(f"$ {resume or cmd}")
                journal.ok("↳ code 0 en 0.00 s")
                return CommandResult(0, avec if marqueur in self._marqueurs else sans, "", 0.0)

        # 1. Check/condition à état : réponse selon la présence du marqueur.
        for rx, marqueur in self._checks:
            if rx.search(cmd):
                present = marqueur in self._marqueurs
                journal.cmd(f"$ {resume or cmd}")
                if present:
                    journal.ok("↳ code 0 en 0.00 s")
                    return CommandResult(0, "", "", 0.0)
                journal.info("↳ code 1 en 0.00 s (état simulé : à faire)")
                return CommandResult(1, "", f"[fake] marqueur '{marqueur}' absent", 0.0)

        # 2. Sinon : la commande réelle passe par les fixtures standard…
        result = self._inner.run(cmd, timeout, input_data, resume)

        # 3. …et si elle matche FAKE_ETAT et réussit, elle pose son marqueur.
        self._appliquer_etat(cmd, result.exit_code)
        return result

    def run_async(self, cmd, on_done, timeout=60, input_data=None, resume=None):
        """Exécute `run` hors thread UI, puis `on_done(result)` DANS le thread UI."""
        def work():
            result = self.run(cmd, timeout, input_data, resume)
            self._async_ready.emit(on_done, result)

        self._pool.start(_Runnable(work))

    # -- utilitaires de test / démo -----------------------------------------
    def marqueurs(self) -> set[str]:
        """Copie des marqueurs posés (diagnostic / tests)."""
        return set(self._marqueurs)

    def poser_marqueur(self, nom: str) -> None:
        """Pose un marqueur d'état simulé sans exécuter de commande.

        Utile pour une étape `speciale` qui, en `--fake`, ne lance aucune commande
        serveur mais doit néanmoins faire basculer son check (ex. l'action « clé
        SSH » de la brique 13 : rien n'est poussé sur un vrai serveur, on simule le
        succès en posant directement le marqueur du check `authorized_keys`).
        """
        self._marqueurs.add(nom)
