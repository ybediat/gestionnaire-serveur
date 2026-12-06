"""core/ssh.py — service SSH (paramiko) + service factice (mode --fake).

Cœur du projet. Contrats FERMES sur lesquels toutes les briques suivantes
s'accrochent :

    CommandResult(exit_code, stdout, stderr, duration)
    StreamHandle : line_received(str), finished(int), stop()
    SshService / FakeSshService : même API exacte (`sftp_get` et `sftp_put` inclus)
    make_ssh_service(fake) -> l'un ou l'autre

Règles d'or (voir CLAUDE.md) :
  * L'interface ne bloque JAMAIS : `run_async` / `stream` travaillent hors du
    thread UI, les callbacks/signaux reviennent dans le thread UI par signal Qt.
  * `run()` est bloquant → réservé à l'intérieur des workers.
  * Chaque commande est tracée dans le journal (`$ cmd` puis code + durée),
    automatiquement, sans que l'appelant s'en occupe.
"""
from __future__ import annotations

import codecs
import os
import hashlib
import re
import shlex
import socket
import threading
import time
import traceback
from dataclasses import dataclass

import paramiko
from PySide6.QtCore import (
    QCoreApplication, QObject, QRunnable, QThread, QThreadPool, QTimer, Signal,
)

from core.fake_fixtures import FIXTURES, appliquer_effets, load_fixture_body
from core.fichiers_proteges import dossier_donnees, ecrire_json, lire_json
from core.journal import journal
from core.ssh_tunnel import (
    FakeSshTunnel,
    SshTunnel,
    SshTunnelManager,
    find_free_local_port,
)

# known_hosts.json vit dans le dossier de données (brique 18), comme config.json.
_KNOWN_HOSTS_PATH = os.path.join(dossier_donnees(), "known_hosts.json")

_CONNECT_TIMEOUT = 15  # secondes pour l'établissement de la connexion

# Filet périodique (voir SshService._verifier_connexion_vivante) : détecte une
# session SSH morte en silence (veille du PC, coupure réseau) qu'aucune action
# explicite n'aurait fait remonter. Ordre de grandeur du keepalive Paramiko
# (set_keepalive(30)), sans y être asservi.
_WATCHDOG_INTERVAL_MS = 20_000

# Plafond de canaux SSH exécutés simultanément (voir SshService.run). Une seule
# connexion SSH est partagée, et sshd limite les canaux concurrents (MaxSessions,
# 10 par défaut). Au lancement, toutes les pages se rafraîchissent d'un coup :
# sans ce plafond, les canaux en trop sont refusés (échecs « code -1 »). La marge
# sous 10 est laissée aux flux (stream) et au SFTP, non comptés ici.
_MAX_CONCURRENT_CHANNELS = 5


# ============================================================================
#                              RÉSULTATS & FLUX
# ============================================================================
@dataclass
class CommandResult:
    """Résultat d'une commande distante. exit_code = -1 si échec local/timeout."""

    exit_code: int
    stdout: str
    stderr: str
    duration: float


class TransferHandle:
    """Poignée annulable d'un transfert SFTP asynchrone."""

    def __init__(self):
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def is_cancelled(self) -> bool:
        return self._cancel.is_set()


class _TransferCancelled(Exception):
    pass


class _FichierHachant:
    """Enveloppe un fichier local pour accumuler son SHA-256 PENDANT `putfo`.

    Évite de relire tout le fichier une seconde fois après l'envoi rien que
    pour l'empreinte : paramiko n'appelle que `.read()` sur le lecteur qu'on
    lui passe (voir `SFTPClient._transfer_with_callback`)."""

    def __init__(self, fichier, empreinte, handle: TransferHandle):
        self._fichier = fichier
        self._empreinte = empreinte
        self._handle = handle

    def read(self, taille=-1):
        if self._handle.is_cancelled():
            raise _TransferCancelled()
        bloc = self._fichier.read(taille)
        self._empreinte.update(bloc)
        return bloc


def _court_stderr(text: str | None, limite: int = 300) -> str:
    """Première ligne d'erreur exploitable d'un stderr, tronquée pour le journal.

    Sert à joindre au code retour le motif réel d'un échec (« Permission denied »,
    « Read-only file system »…) sans déverser tout le flux d'erreur. Renvoie ""
    si le stderr est vide ou ne contient que des espaces.
    """
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= limite else line[:limite].rstrip() + "…"
    return ""


# Silence au bout duquel un tampon partiel est considéré comme une INVITE
# (brique 23). « Continue? [Y/n] » est écrit SANS saut de ligne : sans ce délai,
# un découpage sur `\n` ne l'émettrait jamais et l'utilisateur verrait un flux
# figé sans savoir qu'on l'attend.
_DELAI_INVITE = 0.2

# Séquences ANSI de couleur/attribut, retirées à l'affichage : un QTextEdit ne
# les rend pas, on verrait « [0;32m » un peu partout.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def filtrer_ansi(texte: str) -> str:
    """Retire les séquences ANSI d'une ligne, en préservant le texte."""
    return _ANSI_RE.sub("", texte)


def decouper_flux(tampon: str, morceau: str,
                  silence: bool) -> tuple[list[str], str, bool]:
    """Découpe un flux en lignes, en sachant reconnaître une invite (brique 23).

    Fonction PURE, cœur testable du lecteur interactif (`tests/test_flux_interactif.py`).

    Args:
        tampon: ce qui restait du tour précédent (ligne incomplète).
        morceau: les octets décodés qui viennent d'arriver ("" si rien).
        silence: True si plus rien n'arrive depuis `_DELAI_INVITE`.

    Returns:
        (lignes à émettre, nouveau tampon, drapeau d'invite).

        Quand le drapeau vaut True, la **dernière** entrée de la liste est une
        invite (texte écrit sans saut de ligne) et le tampon a été vidé — ce qui
        garantit du même coup qu'une invite déjà émise ne l'est pas deux fois.
        En pratique le silence implique `morceau` vide, donc la liste ne
        contient alors que l'invite.
    """
    tampon = (tampon + (morceau or "")).replace("\r\n", "\n").replace("\r", "\n")
    lignes: list[str] = []
    while "\n" in tampon:
        ligne, tampon = tampon.split("\n", 1)
        lignes.append(ligne)
    if silence and tampon:
        lignes.append(tampon)
        return lignes, "", True
    return lignes, tampon, False


class StreamHandle(QObject):
    """Poignée d'un flux en cours (logs `-f`, occ verbeux, console interactive…).

    line_received : une ligne SANS retour chariot ni saut de ligne.
    invite_recue  : un texte écrit SANS saut de ligne, qui attend une réponse
                    (mode interactif seulement). Signal DISTINCT à dessein : sur
                    `line_received`, les pages existantes (Logs, occ) recevraient
                    des demi-lignes.
    finished      : code retour (-1 si stoppé ou connexion perdue).
    stop()        : demande l'arrêt (idempotent).
    """

    line_received = Signal(str)
    invite_recue = Signal(str)
    finished = Signal(int)

    def __init__(self, interactif: bool = False):
        super().__init__()
        self._channel = None          # canal paramiko (None en mode fake)
        self._thread = None           # QThread porteur du lecteur
        self._worker = None           # objet lecteur (réf pour éviter le GC)
        self._finished = False
        self._stop_event = threading.Event()
        self._interactif = bool(interactif)

    @property
    def interactif(self) -> bool:
        """Le flux accepte-t-il une saisie en cours de route ? (lecture seule)."""
        return self._interactif

    # -- interne : appelé depuis le thread UI via signal queued -------------
    def _emit_finished(self, code: int) -> None:
        if self._finished:
            return
        self._finished = True
        self.finished.emit(int(code))

    # ------------------------------------------------- saisie (brique 23)
    def send(self, texte: str) -> bool:
        """Écrit une réponse sur le canal (saut de ligne ajouté si absent).

        Sans effet si le flux est terminé ou n'a pas de canal. Le CONTENU n'est
        jamais journalisé : c'est peut-être un mot de passe — seule sa longueur
        l'est. Retourne True si l'envoi a été tenté avec succès.
        """
        ch = self._channel
        if ch is None or self._finished or self._stop_event.is_set():
            return False
        charge = texte if texte.endswith("\n") else texte + "\n"
        try:
            ch.sendall(charge.encode("utf-8"))
        except Exception:  # noqa: BLE001 — canal déjà fermé côté distant
            return False
        journal.info(f"↳ saisie envoyée ({len(texte)} caractères)")
        return True

    def send_ctrl_c(self) -> bool:
        """Envoie Ctrl-C (\\x03) au programme distant.

        Indispensable dès qu'on ouvre la porte de l'interactivité : sans lui,
        une commande qui attend une réponse qu'on ne sait pas donner ne se
        quitte plus. `stop()` (fermeture du canal) reste le recours brutal.
        """
        ch = self._channel
        if ch is None or self._finished:
            return False
        try:
            ch.sendall(b"\x03")
        except Exception:  # noqa: BLE001
            return False
        journal.info("↳ interruption demandée (Ctrl-C)")
        return True

    def stop(self) -> None:
        self._stop_event.set()
        ch = self._channel
        if ch is not None:
            try:
                ch.close()
            except Exception:
                pass

    def attendre_fin(self, timeout_ms: int = 2000) -> bool:
        """Arrête le flux et ATTEND que son QThread soit réellement terminé.

        `stop()` ne fait que demander l'arrêt : le thread lecteur se termine un
        peu plus tard, tout seul. C'est le bon comportement dans l'interface,
        qui ne doit jamais bloquer — mais pas hors interface. Un QThread encore
        en cours au moment où l'objet est détruit fait planter Qt sur-le-champ
        (« QThread: Destroyed while thread is still running », `qFatal` → code
        de sortie 0xC0000409 sous Windows). C'est ce qui arrivait en fin de
        session pytest : un test ouvrait un flux factice, l'interpréteur
        s'arrêtait, et la suite entière rendait un code non nul malgré tous les
        tests au vert.

        À appeler donc partout où il n'y a PAS de boucle d'événements pour
        laisser le thread finir : les tests, et un arrêt de programme.
        Retourne True si le thread s'est bien arrêté dans le délai imparti.
        """
        self.stop()
        thread = self._thread
        if thread is None:
            return True
        try:
            # `quit` explicite : la connexion `reader.done → thread.quit` est
            # queued vers le thread de l'interface, donc jamais délivrée sans
            # boucle d'événements — c'est justement le cas ici.
            thread.quit()
            return bool(thread.wait(timeout_ms))
        except RuntimeError:
            # QThread déjà détruit côté C++ (deleteLater traité) : rien à attendre.
            return True


# ============================================================================
#                         UTILITAIRES DE THREADING
# ============================================================================
class _Runnable(QRunnable):
    """Enveloppe une fonction pour QThreadPool en absorbant les exceptions."""

    def __init__(self, fn):
        super().__init__()
        self._fn = fn

    def run(self):
        try:
            self._fn()
        except Exception:
            last = traceback.format_exc().strip().splitlines()[-1]
            journal.err(f"↳ exception thread : {last}")


def _keep_stream_alive(store: set, handle, thread, reader) -> None:
    """Garde vivants poignée/thread/lecteur jusqu'à la fin du flux.

    Sans cela, un appelant qui laisse filer sa poignée provoquerait la
    destruction du QThread encore en cours d'exécution (crash Qt). On retient
    donc les objets côté service et on les libère sur `thread.finished`.
    """
    record = (handle, thread, reader)
    store.add(record)
    thread.finished.connect(lambda: store.discard(record))


def _attendre_fin_des_flux(store: set, timeout_ms: int) -> None:
    """Arrête les flux de `store` et attend la mort de leurs QThread.

    Complète `stop_all_streams`, qui se contente de *demander* l'arrêt : à la
    sortie du programme il n'y a plus de boucle d'événements pour laisser les
    threads finir, et un QThread détruit alors qu'il tourne encore fait planter
    Qt (`qFatal`, code de sortie 0xC0000409 sous Windows). Fermer l'application
    pendant un suivi `-f` suffisait à le déclencher.

    Le délai est partagé par l'ensemble des flux : la fermeture ne doit jamais
    donner l'impression que l'application est figée.
    """
    debut = time.monotonic()
    for handle, _thread, _reader in list(store):
        restant = timeout_ms - int((time.monotonic() - debut) * 1000)
        try:
            handle.attendre_fin(max(restant, 0))
        except Exception:  # noqa: BLE001 — un flux déjà mort ne doit rien casser
            pass


def _run_with_timeout(fn, timeout: float) -> None:
    """Exécute `fn()` dans un thread daemon avec plafond de temps global.

    Inspiré de `_start_tunnel_with_timeout` (projet RSRH) : garantit qu'un
    `connect()` paramiko qui se bloquerait ne fige pas indéfiniment.
    """
    error: list = [None]

    def runner():
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — on propage après le join
            error[0] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join(timeout=timeout)

    if thread.is_alive():
        raise TimeoutError(f"Connexion SSH expirée après {timeout:.0f} s")
    if error[0] is not None:
        raise error[0]


# ============================================================================
#                    SONDE DE PORT (brique 44 — redémarrage)
# ============================================================================
def sonde_port(host: str, port: int, timeout: float = 2.0) -> bool:
    """Le port TCP `host:port` répond-il à une connexion ? Ne lève jamais.

    Connexion TCP nue (pas de SSH) avec un timeout COURT : sert à savoir
    QUAND un serveur qui redémarre est retombé puis revenu — le port dropbear
    d'abord si le disque est chiffré, le port SSH normal ensuite (brique 44,
    orchestration dans `ui/redemarrage_controleur.py`).

    Fonction bloquante mais brève (au plus `timeout` secondes) : comme pour
    `run()`, c'est à l'APPELANT de ne jamais la lancer depuis le thread UI —
    ici, un thread démon ordinaire suffit (pas de QThread à joindre : voir la
    docstring du contrôleur de redémarrage).
    """
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# ============================================================================
#                     POLITIQUE DE CLÉ D'HÔTE (TOFU, JSON)
# ============================================================================
class CleHoteChangee(paramiko.SSHException):
    """Clé d'hôte différente de celle mémorisée (TOFU) — constaté le 19/08/2026.

    Distincte des autres échecs de connexion : `SshService.connect_to` la
    reconnaît par son TYPE (pas en cherchant du texte dans le message) pour
    proposer un dialogue « c'est normal, se reconnecter quand même » plutôt
    que le seul message d'erreur muet renvoyant à éditer un fichier JSON à la
    main. `hostname` porte l'indexation exacte utilisée par `_KnownHostsStore` :
    `host:port` depuis le 20/08/2026 (une VM ajoutée sur la même IP que le
    vrai serveur, sur un autre port, se voyait refuser la connexion — sa clé
    d'hôte comparée à celle mémorisée pour le port 22 ; `core.deverrouillage`
    a son propre magasin hôte:port, non concerné par ce changement).
    """

    def __init__(self, hostname: str, message: str):
        super().__init__(message)
        self.hostname = hostname


class _KnownHostsStore:
    """Mémorise les clés d'hôte acceptées (TOFU) dans known_hosts.json.

    Première rencontre d'un hôte → on accepte et on mémorise.
    Clé différente à la connexion suivante → on refuse (risque d'usurpation).
    """

    def __init__(self, path: str = _KNOWN_HOSTS_PATH):
        self._path = path

    def _load(self) -> dict:
        data = lire_json(self._path)
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        try:
            ecrire_json(self._path, data)
        except OSError:
            pass  # défaut de persistance non bloquant

    def verify_or_add(self, hostname: str, key) -> None:
        """Valide la clé (TOFU). Lève CleHoteChangee si la clé a changé."""
        keytype = key.get_name()
        fingerprint = key.get_base64()
        data = self._load()
        entry = data.get(hostname)
        if entry is None:
            data[hostname] = {"type": keytype, "key": fingerprint}
            self._save(data)
            return
        if entry.get("type") == keytype and entry.get("key") == fingerprint:
            return
        raise CleHoteChangee(
            hostname,
            f"La clé d'hôte de {hostname} a CHANGÉ depuis la dernière connexion. "
            "Connexion refusée par précaution (risque d'usurpation).",
        )

    def oublier(self, hostname: str) -> None:
        """Retire l'entrée mémorisée : la prochaine connexion réapprend la clé.

        Utilisé quand l'utilisateur confirme explicitement (dialogue de
        `main_window`) que le changement de clé est attendu — jamais appelé
        automatiquement.
        """
        data = self._load()
        if hostname in data:
            del data[hostname]
            self._save(data)


class _TofuPolicy(paramiko.MissingHostKeyPolicy):
    """Confie la décision au magasin TOFU. Appelée pour chaque hôte inconnu.

    Indexée par `host:port`, pas par le seul host (bug constaté le 20/08/2026
    avec une VM ajoutée sur la même IP que le vrai serveur, sur un autre
    port : la clé d'hôte de la VM était comparée à celle mémorisée pour le
    port 22, donc jugée « changée » et refusée). `missing_host_key` ne reçoit
    pas le port — on le fige à la construction, dans `_do_connect`, qui le
    connaît.
    """

    def __init__(self, store: _KnownHostsStore, port: int):
        self._store = store
        self._port = port

    def missing_host_key(self, client, hostname, key):
        self._store.verify_or_add(f"{hostname}:{self._port}", key)


# ============================================================================
#                          LECTEUR DE FLUX (RÉEL)
# ============================================================================
def _rendre_au_thread_principal(lecteur: QObject) -> None:
    """Rattache un lecteur de flux au thread de l'interface avant sa fin.

    À appeler depuis `run()`, dans le thread du flux, juste avant `done.emit`.

    Pourquoi : `thread.finished` déclenche `lecteur.deleteLater`. Si le lecteur
    appartient encore au thread du flux, il est détruit LÀ, et comme c'est une
    classe Python, son destructeur C++ doit reprendre le GIL tout en tenant un
    verrou interne de Qt (verrous des connexions signal/slot, partagés entre
    objets). Si, au même instant, le thread de l'interface tient le GIL et
    attend ce même verrou (ex. `appendHtml` du dock Journal qui met à jour sa
    barre de défilement), les deux threads s'attendent pour toujours : appli
    figée, aucune exception, console vide (constaté le 28/11/2026).

    Rattaché au thread de l'interface, le lecteur y est détruit, là où le GIL
    est déjà tenu : l'interblocage devient impossible. `moveToThread` est
    permis ici car on « pousse » l'objet depuis son propre thread.
    """
    app = QCoreApplication.instance()
    if app is not None and lecteur.thread() is not app.thread():
        lecteur.moveToThread(app.thread())


class _StreamReader(QObject):
    """Lit un canal paramiko (pty, stdout+stderr fusionnés) ligne par ligne.

    En mode `interactif` (brique 23), un tampon partiel resté silencieux plus de
    `_DELAI_INVITE` est émis sur `invite` : c'est ainsi qu'on voit un
    « Continue? [Y/n] », écrit sans saut de ligne. Le découpage lui-même vit
    dans `decouper_flux`, fonction pure et testée.
    """

    line = Signal(str)
    invite = Signal(str)
    done = Signal(int)

    def __init__(self, channel, stop_event: threading.Event,
                 interactif: bool = False):
        super().__init__()
        self._channel = channel
        self._stop = stop_event
        self._interactif = bool(interactif)

    def run(self):
        chan = self._channel
        chan.settimeout(0.1)
        pending = ""
        decodeur = codecs.getincrementaldecoder("utf-8")(errors="replace")
        exit_code = -1
        dernier_octet = time.monotonic()
        try:
            while not self._stop.is_set():
                data = b""
                fini = False
                try:
                    data = chan.recv(4096)
                    fini = not data              # EOF côté serveur
                except socket.timeout:
                    pass
                except Exception:
                    break
                # SANS pty (mode `input_data`), stderr est un canal SÉPARÉ que
                # cette boucle ignorait : « Sorry, try again » de sudo, comme
                # tout message d'erreur, n'apparaissait donc NULLE PART — flux
                # vide, code 1, et l'utilisateur sans explication. Avec un pty
                # (les deux autres modes), les deux flux sont déjà fusionnés et
                # `recv_stderr_ready()` reste faux : lecture inoffensive.
                try:
                    while chan.recv_stderr_ready():
                        data += chan.recv_stderr(4096)
                except Exception:  # noqa: BLE001 — canal en train de se fermer
                    pass
                if data:
                    dernier_octet = time.monotonic()
                elif fini or (chan.exit_status_ready() and not chan.recv_ready()
                              and not chan.recv_stderr_ready()):
                    break
                silence = (
                    self._interactif
                    and (time.monotonic() - dernier_octet) >= _DELAI_INVITE
                )
                lignes, pending, est_invite = decouper_flux(
                    pending, decodeur.decode(data, final=False), silence
                )
                for index, ligne in enumerate(lignes):
                    dernier = index == len(lignes) - 1
                    if est_invite and dernier:
                        self.invite.emit(ligne)
                    else:
                        self.line.emit(ligne)
            # Un caractère UTF-8 peut chevaucher deux appels à `recv`. Le
            # décodeur incrémental le garde jusqu'au bloc suivant ; à l'EOF, on
            # vide son éventuel dernier fragment avant d'émettre le tampon.
            reste = decodeur.decode(b"", final=True)
            if reste:
                lignes, pending, _ = decouper_flux(pending, reste, False)
                for ligne in lignes:
                    self.line.emit(ligne)
            if pending:
                self.line.emit(pending)
            if not self._stop.is_set():
                # recv_exit_status() bloque jusqu'à l'arrivée du code. À l'EOF, le
                # code n'est pas toujours « ready » dans l'instant (course EOF /
                # paquet exit-status) : avec l'ancien garde exit_status_ready(), on
                # émettait -1 par erreur pour une commande pourtant réussie.
                exit_code = chan.recv_exit_status()
        except Exception:
            exit_code = -1
        # Avant `done` : voir `_rendre_au_thread_principal` (interblocage GIL / Qt).
        _rendre_au_thread_principal(self)
        self.done.emit(exit_code)


def _tunnel_ssh_command(config, local_port: int, remote_port: int) -> str:
    """Commande `ssh -L` équivalente au tunnel, pour affichage pédagogique au journal.

    Redirige le port local `local_port` (127.0.0.1) vers `127.0.0.1:remote_port`
    côté serveur, à travers la connexion SSH. Reflète l'hôte/utilisateur configurés.
    """
    host = "serveur"
    user = ""
    if config is not None:
        try:
            host = config.get("host") or host
        except KeyError:
            pass
        try:
            user = config.get("user") or ""
        except KeyError:
            pass
    cible = f"{user}@{host}" if user else host
    return f"ssh -L {local_port}:127.0.0.1:{remote_port} {cible}"


# ============================================================================
#        DEUX SECRETS SUR UNE MÊME ENTRÉE STANDARD (sudo + programme)
# ============================================================================
# Quand le programme lancé par `sudo` lit lui-même un secret sur stdin
# (`cryptsetup --key-file=-`), le mot de passe sudo et ce secret se suivent sur
# la même entrée standard. Piège corrigé le 26/11/2026 : si sudo NE LIT PAS sa
# ligne (règle NOPASSWD, identifiants encore en cache), le mot de passe sudo
# part au programme et devient PARTIE de la passphrase LUKS — le disque ne
# s'ouvre plus ensuite avec la passphrase seule.
#
# Parade, qui ne dépend d'aucune détection : un repère suit le mot de passe.
# Le programme est lancé par un petit `sh` qui lit l'entrée standard ligne par
# ligne JUSQU'AU repère, puis cède la place au programme (`exec "$@"`) : que
# sudo ait lu sa ligne ou non, le programme ne reçoit que ce qui suit le
# repère. `read` d'un shell lit octet par octet sur un tube : il n'avale rien
# au-delà du repère. Repère jamais trouvé → rien n'est lancé.
REPERE_FIN_SUDO = "--fin-du-mot-de-passe-sudo-3f9c1e--"
_SAUT_JUSQU_AU_REPERE = (
    'while IFS= read -r l; do [ "$l" = %s ] && exec "$@"; done; '
    'echo "Entrée standard incomplète : rien n’a été lancé." >&2; exit 1'
) % REPERE_FIN_SUDO
# Ce qui s'intercale entre `sudo -S -p ''` et le programme.
ENVELOPPE_ENTREE = f"sh -c {shlex.quote(_SAUT_JUSQU_AU_REPERE)} sh"


def sans_enveloppe_entree(cmd: str) -> str:
    """La commande telle qu'écrite, sans l'enveloppe ci-dessus (mode fake)."""
    return (cmd or "").replace(ENVELOPPE_ENTREE + " ", "", 1)


# ============================================================================
#                            SERVICE SSH RÉEL
# ============================================================================
# Commande de détection du compte. `id -u` est universelle, instantanée, sans
# effet de bord, et lisible au journal — on voit ce que l'appli demande.
CMD_UID = "id -u"

# Refus de `sudo -S` : le mot de passe saisi était faux (ou absent). Sans
# détection, il resterait en mémoire pour toute la session et TOUTES les
# actions root échoueraient ensuite sans que rien ne dise pourquoi — une faute
# de frappe condamnerait la session entière.
#
# Messages traduits par sudo selon la locale du serveur : les deux jeux, VO et
# français, sont couverts. Volontairement pas de « permission denied » ici :
# c'est un refus du noyau (root manquait), pas du mot de passe.
_REFUS_SUDO_RE = re.compile(
    r"sorry, try again"
    r"|incorrect password attempt"
    r"|no password was provided"
    r"|a password is required"
    r"|d[ée]sol[ée], (?:essayez|r[ée]essayez)"
    r"|tentative[s]? de mot de passe incorrecte"
    r"|mot de passe incorrect"
    r"|aucun mot de passe n'a [ée]t[ée] fourni",
    re.IGNORECASE,
)


def est_refus_sudo(cmd: str, texte: str) -> bool:
    """Le serveur a-t-il refusé le mot de passe sudo de cette commande ?

    Exige `sudo -S` dans la commande : sans ce garde-fou, la sortie d'un
    programme quelconque contenant « mot de passe incorrect » (un `psql` qui
    refuse une connexion, par exemple) ferait oublier un mot de passe sudo
    pourtant valide. Se tromper dans l'autre sens ne coûte qu'une saisie.
    """
    if "sudo -S" not in (cmd or ""):
        return False
    return _REFUS_SUDO_RE.search(texte or "") is not None


def _detecter_root(service) -> None:
    """Renseigne `service._est_root` juste après la connexion.

    Appelée depuis un worker (jamais le thread UI), donc `run()` bloquant est
    permis. Toute défaillance laisse `None` : « je ne sais pas » se traduit
    ailleurs par « redemande le mot de passe », qui est le côté sûr de l'erreur.
    """
    try:
        resultat = service.run(CMD_UID, timeout=10)
        if resultat.exit_code == 0:
            service._est_root = resultat.stdout.strip() == "0"
        else:
            service._est_root = None
    except Exception:  # noqa: BLE001 — jamais bloquant pour la connexion
        service._est_root = None


# Adresse LAN réelle du serveur, indépendante de l'hôte de connexion (jeton
# `__HOST_LAN__`, voir `core/parcours.py`) : ce dernier peut être une adresse
# distante (VPN, DDNS) qui n'est l'interface d'aucun service LAN-only comme
# Glances. On exclut les interfaces virtuelles par leur NOM plutôt que par
# plage d'IP : une plage seule (ex. exclure 172.16.0.0/12 pour Docker)
# laisserait passer l'IP WireGuard par défaut de wg-easy (10.8.0.0/24), qui
# n'est pas plus une IP LAN que l'hôte de connexion distant.
CMD_IP_LAN = (
    "ip -4 -o addr show scope global up | "
    "awk '$2 !~ /^(docker|br-|veth|wg|tun|tap)/ {print $4; exit}' | cut -d/ -f1"
)


def _detecter_ip_lan(service) -> None:
    """Renseigne `service._ip_lan` juste après la connexion.

    Chaîne vide si la commande échoue ou ne trouve aucune interface physique —
    c'est le signal pour `__HOST_LAN__` de retomber sur `__HOST__`.
    """
    try:
        resultat = service.run(CMD_IP_LAN, timeout=10)
        service._ip_lan = resultat.stdout.strip() if resultat.exit_code == 0 else ""
    except Exception:  # noqa: BLE001 — jamais bloquant pour la connexion
        service._ip_lan = ""


def _message_echec_connexion(exc: Exception) -> str:
    """Traduit une exception d'échec de connexion en message clair (français).

    `paramiko`/`socket` ne parlent qu'anglais et exposent leurs détails
    internes bruts (« Error reading SSH protocol banner », un `errno`…) —
    constaté le 20/08/2026 avec une VM éteinte : la connexion TCP aboutit
    parfois quand même (répondeur intermédiaire, port qui traîne), puis rien
    ne vient côté SSH. Sans traduction, l'utilisateur voit une trace
    paramiko et croit l'appli en défaut plutôt que le serveur simplement
    hors ligne. `CleHoteChangee` et le `TimeoutError` maison de
    `_run_with_timeout` sont déjà en français : on les laisse passer tels quels.
    """
    if isinstance(exc, CleHoteChangee):
        return str(exc)
    texte = str(exc)
    if isinstance(exc, TimeoutError) and "expirée" in texte:
        return texte
    if isinstance(exc, paramiko.AuthenticationException):
        return "Authentification refusée (identifiant, mot de passe ou clé incorrects)."
    if isinstance(exc, EOFError) or "error reading ssh protocol banner" in texte.lower():
        return ("Connexion coupée avant toute réponse SSH — le serveur est "
                "peut-être éteint, encore en train de démarrer, ou le port "
                "ne correspond à aucun service SSH.")
    if isinstance(exc, ConnectionRefusedError) or "connection refused" in texte.lower():
        return "Connexion refusée : rien n'écoute sur ce port (service SSH arrêté ou port erroné ?)."
    if "no route to host" in texte.lower() or "network is unreachable" in texte.lower():
        return "Hôte injoignable sur le réseau (serveur éteint ou hors réseau ?)."
    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in texte.lower():
        return "Délai dépassé sans réponse — hôte injoignable."
    return texte


def est_echec_auth(exc: Exception) -> bool:
    """L'échec de connexion vient-il d'identifiants refusés (mot de passe ou
    clé), et non d'un serveur injoignable ?

    `main_window` s'en sert pour OUBLIER le mot de passe SSH mémorisé : le
    resservir en boucle ne mène nulle part quand le serveur vient de le
    refuser (constaté après la réinstallation d'un serveur de test avec un
    nouveau mot de passe — l'appli retentait indéfiniment l'ancien, en
    silence, sans jamais rouvrir la saisie).
    """
    return isinstance(exc, paramiko.AuthenticationException)


class SshService(QObject):
    """Connexion SSH persistante (paramiko) + exécution asynchrone."""

    state_changed = Signal(str)  # "déconnecté" | "connexion" | "connecté" | "erreur: …"
    # Le serveur a refusé le mot de passe sudo. Émis d'un worker, reçu dans le
    # thread UI (connexion automatique = file d'attente). `main_window` l'écoute
    # et fait oublier le mot de passe mémorisé.
    sudo_refuse = Signal()
    # Le serveur a refusé l'authentification SSH (mot de passe ou clé). Émis
    # d'un worker en plus de `state_changed("erreur: …")` : `main_window`
    # oublie alors le mot de passe mémorisé, sans quoi `_ensure_password` le
    # resservirait à l'identique à chaque tentative suivante.
    auth_refusee = Signal()
    # La clé d'hôte a changé depuis la dernière connexion (hostname, message).
    # Émis d'un worker ; `main_window` propose un dialogue de confirmation
    # plutôt que le seul message d'erreur (constaté le 19/08/2026).
    cle_hote_changee = Signal(str, str)

    # Signaux internes de re-routage vers le thread UI.
    _async_ready = Signal(object, object)         # (on_done, CommandResult)
    _progress_ready = Signal(object, object, object)  # (on_progress, fait, total)
    _sftp_done_ready = Signal(object, bool, str)  # (on_done, ok, message)

    def __init__(self, config=None):
        super().__init__()
        self._config = config
        self._client = None
        self._connected = False
        self._cible_connectee: tuple[str, int] | None = None
        self._pool = QThreadPool.globalInstance()
        self._known_hosts = _KnownHostsStore()
        self._live_streams: set = set()
        self._tunnel_mgr = SshTunnelManager()
        # Plafonne les canaux `run()` simultanés (rafale du démarrage → file d'attente).
        self._channel_slots = threading.BoundedSemaphore(_MAX_CONCURRENT_CHANNELS)

        # None tant qu'on n'a pas demandé au serveur (voir `_detecter_root`).
        self._est_root = None
        # "" tant qu'on n'a pas demandé au serveur (voir `_detecter_ip_lan`).
        self._ip_lan = ""

        # Filet de connexion (voir _verifier_connexion_vivante) : piloté par
        # state_changed lui-même (_piloter_watchdog), jamais démarré/arrêté
        # depuis un worker — QTimer n'est manipulable que depuis son thread.
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(_WATCHDOG_INTERVAL_MS)
        self._watchdog.timeout.connect(self._verifier_connexion_vivante)

        self._async_ready.connect(self._deliver_async)
        self._progress_ready.connect(self._deliver_progress)
        self._sftp_done_ready.connect(self._deliver_sftp_done)
        self.state_changed.connect(self._piloter_watchdog)

    @property
    def est_root(self):
        """True/False une fois la connexion établie, None si on ne sait pas.

        Sert à `ui.helpers.preparer_sudo` : sur un compte déjà root, réclamer un
        mot de passe sudo n'aurait aucun sens. En cas de doute (None), on
        redemande — se tromper dans ce sens ne coûte qu'une saisie inutile.
        """
        return self._est_root

    @property
    def ip_lan(self) -> str:
        """IP LAN réelle du serveur une fois connu, "" si inconnue.

        Sert au jeton `__HOST_LAN__` des parcours (voir `core/parcours.py`).
        """
        return self._ip_lan

    def cible_connectee(self) -> tuple[str, int] | None:
        """Hôte et port de la session SSH actuellement ouverte."""
        return self._cible_connectee if self.is_connected() else None

    # ------------------------------------------------ livraison thread UI
    def _deliver_async(self, on_done, result):
        if on_done is not None:
            on_done(result)

    def _deliver_progress(self, on_progress, done, total):
        if on_progress is not None:
            on_progress(done, total)

    def _deliver_sftp_done(self, on_done, ok, message):
        if on_done is not None:
            on_done(ok, message)

    # ------------------------------------------------------------ connexion
    def connect_to(self, host, port, user, key_path="", password=None):
        """Connexion asynchrone. Émet state_changed au fil des étapes."""
        self._cible_connectee = None
        self.state_changed.emit("connexion")

        def echec(exc):
            # Une clé d'hôte changée est signalée à part : `main_window` peut
            # alors proposer de l'accepter et se reconnecter, plutôt que
            # laisser l'utilisateur devant un message d'erreur muet.
            if isinstance(exc, CleHoteChangee):
                self.cle_hote_changee.emit(exc.hostname, str(exc))
            if est_echec_auth(exc):
                self.auth_refusee.emit()
            self.state_changed.emit(f"erreur: {_message_echec_connexion(exc)}")

        def work():
            alt = ""
            alt_port = port
            cible_connectee = (host, int(port))
            if self._config is not None:
                try:
                    alt = self._config.get("alt_host") or ""
                except KeyError:
                    alt = ""
                try:
                    alt_port = int(self._config.get("alt_port") or port)
                except KeyError:
                    alt_port = port
            try:
                client = self._do_connect(host, port, user, key_path, password)
            except CleHoteChangee as exc:
                # Pas de repli sur `alt` ici : un changement de clé d'hôte est
                # une décision de sécurité, pas une histoire d'adresse injoignable.
                echec(exc)
                return
            except Exception as exc:  # noqa: BLE001
                if alt and alt != host:
                    journal.info(f"Hôte {host} injoignable, essai du repli {alt}:{alt_port}…")
                    try:
                        client = self._do_connect(alt, alt_port, user, key_path, password)
                        cible_connectee = (alt, alt_port)
                    except Exception as exc2:  # noqa: BLE001
                        echec(exc2)
                        return
                else:
                    echec(exc)
                    return
            self._client = client
            self._connected = True
            self._cible_connectee = cible_connectee
            # On est dans un worker : `run()` bloquant est autorisé ici, et
            # c'est le seul moment où poser la question a du sens.
            _detecter_root(self)
            _detecter_ip_lan(self)
            self.state_changed.emit("connecté")

        self._pool.start(_Runnable(work))

    def _do_connect(self, host, port, user, key_path, password):
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(_TofuPolicy(self._known_hosts, int(port)))
        kwargs = dict(
            hostname=host,
            port=int(port),
            username=user,
            timeout=_CONNECT_TIMEOUT,
            banner_timeout=_CONNECT_TIMEOUT,
            auth_timeout=_CONNECT_TIMEOUT,
            allow_agent=False,
            look_for_keys=False,
        )
        if key_path:
            kwargs["key_filename"] = key_path
        else:
            kwargs["password"] = password

        _run_with_timeout(lambda: client.connect(**kwargs), _CONNECT_TIMEOUT + 5)

        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)
        return client

    def oublier_cle_hote(self, hostname: str) -> None:
        """Efface la clé d'hôte mémorisée pour `hostname` (TOFU réinitialisé).

        Réservé au dialogue de confirmation de `main_window` après un signal
        `cle_hote_changee` — jamais appelé automatiquement. La prochaine
        connexion réapprend et remémorise la clé présentée par le serveur.
        """
        self._known_hosts.oublier(hostname)

    def disconnect(self):
        self.stop_all_tunnels()
        self._connected = False
        self._cible_connectee = None
        self._est_root = None
        self._ip_lan = ""
        client = self._client
        self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        self.state_changed.emit("déconnecté")

    def is_connected(self) -> bool:
        if not self._connected or self._client is None:
            return False
        transport = self._client.get_transport()
        return transport is not None and transport.is_active()

    def _piloter_watchdog(self, state: str) -> None:
        """Démarre/arrête le filet avec l'état de connexion.

        `state_changed` est livré dans le thread UI même quand il est émis
        depuis un worker (connexion Qt automatiquement mise en file quand
        émetteur et récepteur vivent dans des threads différents) : c'est
        le seul endroit sûr pour toucher au QTimer.
        """
        if state == "connecté":
            self._watchdog.start()
        else:
            self._watchdog.stop()

    def _verifier_connexion_vivante(self) -> None:
        """Filet périodique : détecte une session SSH morte en silence (veille
        du PC, coupure réseau, timeout serveur) qu'aucune action explicite
        n'aurait fait remonter — jusqu'ici, le chip continuait d'afficher
        « connecté » indéfiniment, et chaque page échouait séparément sans
        que rien ne relie ces échecs à une session perdue (constaté le
        25/08/2026 via un tunnel resté accroché à un transport mort).

        Ne reconnecte pas — se contente de rendre l'état honnête. `disconnect()`
        fait exactement ce qu'il faut : ferme les tunnels, oublie le mot de passe
        sudo (voir `ui.helpers.oublier_mot_de_passe_sudo`, câblé sur
        `state_changed`) et émet l'état, qui arrête ce timer en retour.
        """
        if self._connected and not self.is_connected():
            self.disconnect()

    # ------------------------------------------------------------ tunnels SSH
    def start_tunnel(
        self,
        container_name: str,
        remote_port: int,
        preferred_local_port: int | None = None,
    ) -> int | None:
        if not self.is_connected() or self._client is None:
            return None
        transport = self._client.get_transport()
        if transport is None:
            return None
        pref = preferred_local_port if preferred_local_port is not None else remote_port
        local_port = find_free_local_port(pref)
        journal.cmd(_tunnel_ssh_command(self._config, local_port, remote_port))
        tunnel = SshTunnel(transport, local_port, remote_port)
        if tunnel.start():
            self._tunnel_mgr.add_tunnel(container_name, tunnel)
            return local_port
        return None

    def stop_tunnel(self, container_name: str) -> bool:
        return self._tunnel_mgr.stop_tunnel(container_name)

    def stop_all_tunnels(self) -> None:
        self._tunnel_mgr.stop_all()

    def is_tunnel_active(self, container_name: str) -> bool:
        return self._tunnel_mgr.is_active(container_name)

    def get_active_tunnel_port(self, container_name: str) -> int | None:
        return self._tunnel_mgr.get_local_port(container_name)

    # ------------------------------------------------------------ exécution
    def run(self, cmd, timeout=60, input_data=None, resume=None) -> CommandResult:
        """BLOQUANT — à n'appeler QUE depuis un worker. Trace dans le journal.

        `input_data` (str|bytes) est écrit sur l'entrée standard de la commande
        puis l'écriture est close : sert à passer un secret (passphrase LUKS via
        `cryptsetup --key-file=-`) SANS le mettre en argument (donc absent du
        journal, de `ps`, etc.).

        `resume` (brique 70) est la ligne à tracer À LA PLACE de la commande,
        quand celle-ci CONTIENT la donnée : l'éditeur de fichiers embarque le
        fichier dans un heredoc — c'est imposé par `sudo -S`, qui occupe déjà
        l'entrée standard — et un `.env` afficherait donc ses mots de passe dans
        le dock Journal. Rien d'autre ne change : code retour, durée et
        détection du refus sudo portent toujours sur la vraie commande.
        """
        start = time.monotonic()
        journal.cmd(f"$ {resume or cmd}")
        client = self._client
        if client is None or not self._connected:
            result = CommandResult(-1, "", "non connecté au serveur", time.monotonic() - start)
            journal.err(f"↳ échec (non connecté) en {result.duration:.2f} s")
            return result
        # Attend un créneau libre avant d'ouvrir un canal : les commandes en
        # rafale font la queue au lieu d'être refusées par sshd (voir plus haut).
        self._channel_slots.acquire()
        try:
            stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
            if input_data is not None:
                payload = input_data.encode("utf-8") if isinstance(input_data, str) else input_data
                try:
                    stdin.write(payload)
                    stdin.flush()
                    stdin.channel.shutdown_write()
                except Exception:  # noqa: BLE001 — canal déjà fermé côté distant
                    pass
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            code = stdout.channel.recv_exit_status()
            result = CommandResult(code, out, err, time.monotonic() - start)
        except Exception as exc:  # noqa: BLE001
            result = CommandResult(-1, "", str(exc), time.monotonic() - start)
        finally:
            self._channel_slots.release()
        if result.exit_code == 0:
            journal.ok(f"↳ code {result.exit_code} (réussite) en {result.duration:.2f} s")
        else:
            journal.err(f"↳ code {result.exit_code} (échec) en {result.duration:.2f} s")
            detail = _court_stderr(result.stderr)
            if detail:
                journal.err(f"↳ {detail}")
            if est_refus_sudo(cmd, result.stderr):
                self.sudo_refuse.emit()
        return result

    def run_async(self, cmd, on_done, timeout=60, input_data=None, resume=None):
        """Exécute `cmd` hors thread UI, puis `on_done(result)` DANS le thread UI."""
        def work():
            result = self.run(cmd, timeout, input_data, resume)
            self._async_ready.emit(on_done, result)

        self._pool.start(_Runnable(work))

    @property
    def supporte_interactif(self) -> bool:
        """Ce service sait-il dialoguer avec un programme distant ? (brique 23)."""
        return True

    def stream(self, cmd, input_data=None, interactif=False) -> StreamHandle:
        """Ouvre un flux. Retourne un StreamHandle immédiatement.

        TROIS MODES, à ne surtout pas fusionner :

        * **par défaut** — pty simple : suivis (`docker logs -f`), sorties
          verbeuses. `stop()` tue réellement la commande distante.
        * **`input_data`** (brique 22) — la saisie est connue d'avance : elle est
          écrite puis l'écriture est close. La session est ouverte **SANS pty**.
          Avec un pty, le terminal ré-affiche ce qu'on lui écrit : l'appli écrit
          le mot de passe sudo AVANT que sudo n'ait pu couper l'écho, il
          réapparaîtrait donc dans les lignes du flux, à l'écran. Sans pty,
          aucun écho ; APT détecte en prime l'absence de terminal et produit une
          sortie ligne à ligne propre.
        * **`interactif`** (brique 23) — la saisie arrive au fil de l'eau, via
          `StreamHandle.send()`. Là il FAUT un pty, sinon les programmes qui
          posent des questions ne les posent pas. Aucune fuite : c'est le
          programme distant lui-même qui coupe l'écho quand il demande un mot de
          passe (`sudo`, `passwd`).

        Unifier les deux derniers réintroduirait la fuite de mot de passe de la
        brique 22 : ils s'excluent, et le demander lève `ValueError`.

        Le journal ne trace que la commande — jamais l'entrée standard, jamais
        les saisies (seulement leur longueur, voir `StreamHandle.send`).

        Contrepartie assumée du mode `input_data` : sans pty, `stop()` ferme le
        canal mais ne tue pas toujours le processus distant. Ce sont des gestes
        courts et explicites (trois boutons APT), pas des suivis permanents.
        """
        if interactif and input_data is not None:
            raise ValueError(
                "stream() : `interactif` et `input_data` s'excluent — le premier "
                "exige un pty, le second l'interdit (fuite du mot de passe)."
            )
        handle = StreamHandle(interactif=interactif)
        journal.cmd(f"$ {cmd}")
        client = self._client
        if client is None or not self._connected:
            journal.err("↳ flux impossible (non connecté)")
            QTimer.singleShot(0, lambda: handle._emit_finished(-1))
            return handle
        try:
            transport = client.get_transport()
            channel = transport.open_session(timeout=_CONNECT_TIMEOUT)
            if interactif:
                # `dumb` limite les séquences de couleur et de repositionnement
                # (un QTextEdit ne sait pas les rendre) ; la largeur généreuse
                # évite que les programmes coupent eux-mêmes leurs lignes.
                channel.get_pty(term="dumb", width=200, height=50)
            elif input_data is None:
                channel.get_pty()
            channel.exec_command(cmd)
            if input_data is not None:
                payload = (input_data.encode("utf-8")
                           if isinstance(input_data, str) else input_data)
                channel.sendall(payload)
                channel.shutdown_write()
        except Exception as exc:  # noqa: BLE001
            journal.err(f"↳ flux impossible : {exc}")
            QTimer.singleShot(0, lambda: handle._emit_finished(-1))
            return handle

        handle._channel = channel
        thread = QThread()
        reader = _StreamReader(channel, handle._stop_event, interactif=interactif)
        reader.moveToThread(thread)
        reader.line.connect(handle.line_received)
        reader.invite.connect(handle.invite_recue)
        reader.done.connect(handle._emit_finished)
        reader.done.connect(lambda code: journal.info(f"↳ flux terminé (code {code})"))
        if input_data is not None:
            # Un geste APT ou une commande de « Mes services » lancée avec le
            # mot de passe sudo : si le serveur le refuse, on l'apprend ici.
            reader.line.connect(
                lambda ligne, c=cmd: self._signaler_refus_sudo(c, ligne)
            )
        thread.started.connect(reader.run)
        reader.done.connect(thread.quit)
        thread.finished.connect(reader.deleteLater)
        thread.finished.connect(thread.deleteLater)
        handle._thread = thread
        handle._worker = reader
        _keep_stream_alive(self._live_streams, handle, thread, reader)
        thread.start()
        return handle

    def _signaler_refus_sudo(self, cmd: str, ligne: str) -> None:
        """Relaie un refus de mot de passe repéré dans une ligne de flux."""
        if est_refus_sudo(cmd, ligne):
            self.sudo_refuse.emit()

    # ------------------------------------------------------- flux en cours
    def has_live_streams(self) -> bool:
        """Un flux (logs -f, occ verbeux…) tourne-t-il encore ?"""
        return bool(self._live_streams)

    def stop_all_streams(self) -> None:
        """Stoppe proprement tous les flux vivants (bascule de serveur, sortie).

        Sans cela, un `follow` continue de tourner après destruction des pages
        qui l'écoutaient — flagrant en `--fake` où le lecteur factice boucle
        jusqu'à `stop()`.
        """
        for handle, _thread, _reader in list(self._live_streams):
            try:
                handle.stop()
            except Exception:  # noqa: BLE001 — un flux déjà mort ne doit rien casser
                pass

    def attendre_fin_des_flux(self, timeout_ms: int = 2000) -> None:
        """`stop_all_streams`, mais en attendant vraiment (sortie du programme)."""
        _attendre_fin_des_flux(self._live_streams, timeout_ms)

    # --------------------------------------------------------------- SFTP
    def sftp_get(self, remote, local, on_progress, on_done):
        """Télécharge `remote` → `local`. on_progress(fait, total), on_done(ok, message)."""
        handle = TransferHandle()

        def work():
            journal.cmd(f"$ sftp get {remote} → {local}")
            client = self._client
            if client is None or not self._connected:
                self._sftp_done_ready.emit(on_done, False, "non connecté au serveur")
                return
            temporaire = local + ".part"
            sftp = None
            try:
                sftp = client.open_sftp()

                def cb(done, total):
                    if handle.is_cancelled():
                        raise _TransferCancelled()
                    self._progress_ready.emit(on_progress, done, total)

                if handle.is_cancelled():
                    raise _TransferCancelled()
                sftp.get(remote, temporaire, callback=cb)
                if handle.is_cancelled():
                    raise _TransferCancelled()
                os.replace(temporaire, local)
                journal.ok(f"↳ téléchargement terminé : {local}")
                self._sftp_done_ready.emit(on_done, True, "")
            except _TransferCancelled:
                try:
                    os.remove(temporaire)
                except OSError:
                    pass
                journal.info(f"↳ téléchargement annulé : {local}")
                self._sftp_done_ready.emit(on_done, False, "transfert annulé")
            except Exception as exc:  # noqa: BLE001
                try:
                    os.remove(temporaire)
                except OSError:
                    pass
                journal.err(f"↳ échec téléchargement : {exc}")
                self._sftp_done_ready.emit(on_done, False, str(exc))
            finally:
                if sftp is not None:
                    try:
                        sftp.close()
                    except Exception:  # noqa: BLE001
                        pass

        self._pool.start(_Runnable(work))
        return handle

    def sftp_put(self, local, remote, on_progress, on_done):
        """Envoie `local` vers `remote` via un fichier distant atomique `.part`."""
        handle = TransferHandle()

        def work():
            journal.cmd(f"$ sftp put {local} → {remote}")
            client = self._client
            if client is None or not self._connected:
                self._sftp_done_ready.emit(on_done, False, "non connecté au serveur")
                return
            temporaire = remote + ".part"
            sftp = None
            try:
                sftp = client.open_sftp()

                def cb(done, total):
                    if handle.is_cancelled():
                        raise _TransferCancelled()
                    self._progress_ready.emit(on_progress, done, total)

                if handle.is_cancelled():
                    raise _TransferCancelled()
                taille_locale = os.path.getsize(local)
                # Empreinte accumulée PENDANT l'envoi (`_FichierHachant`), pas
                # relue après coup : évite de reparcourir tout le fichier local
                # une seconde fois pour un dump/une archive de plusieurs Go.
                empreinte_locale = hashlib.sha256()
                with open(local, "rb") as source:
                    sftp.putfo(
                        _FichierHachant(source, empreinte_locale, handle),
                        temporaire, file_size=taille_locale, callback=cb, confirm=True,
                    )
                if handle.is_cancelled():
                    raise _TransferCancelled()
                if sftp.stat(temporaire).st_size != taille_locale:
                    raise OSError("taille distante différente du fichier local")
                # `client.exec_command` directement (pas `self.run`, dont le
                # timeout par défaut de 60 s couperait un `sha256sum` sur un
                # gros fichier) : tracé à la main pour rester dans le journal
                # comme toute autre commande serveur.
                empreinte_cmd = f"sha256sum -- {shlex.quote(temporaire)}"
                journal.cmd(f"$ {empreinte_cmd}")
                _stdin, stdout, stderr = client.exec_command(empreinte_cmd)
                empreinte_distante = stdout.read().decode("utf-8", errors="replace").split()
                erreur_empreinte = stderr.read().decode("utf-8", errors="replace").strip()
                code_empreinte = stdout.channel.recv_exit_status()
                if code_empreinte == 0:
                    journal.ok(f"↳ code {code_empreinte} (réussite)")
                else:
                    journal.err(f"↳ code {code_empreinte} (échec)")
                if (code_empreinte != 0 or not empreinte_distante
                        or empreinte_distante[0] != empreinte_locale.hexdigest()):
                    raise OSError(erreur_empreinte or "empreinte distante différente du fichier local")
                # `posix_rename` remplace atomiquement quand le serveur l'offre.
                # Le repli `rename` convient à notre dossier d'import UUID, vide.
                try:
                    sftp.posix_rename(temporaire, remote)
                except (AttributeError, IOError):
                    sftp.rename(temporaire, remote)
                journal.ok(f"↳ envoi terminé : {remote}")
                self._sftp_done_ready.emit(on_done, True, "")
            except _TransferCancelled:
                if sftp is not None:
                    try:
                        sftp.remove(temporaire)
                    except Exception:  # noqa: BLE001
                        pass
                journal.info(f"↳ envoi annulé : {remote}")
                self._sftp_done_ready.emit(on_done, False, "transfert annulé")
            except Exception as exc:  # noqa: BLE001
                if sftp is not None:
                    try:
                        sftp.remove(temporaire)
                    except Exception:  # noqa: BLE001
                        pass
                journal.err(f"↳ échec envoi : {exc}")
                self._sftp_done_ready.emit(on_done, False, str(exc))
            finally:
                if sftp is not None:
                    try:
                        sftp.close()
                    except Exception:  # noqa: BLE001
                        pass

        self._pool.start(_Runnable(work))
        return handle


# ============================================================================
#                        LECTEUR DE FLUX (FACTICE)
# ============================================================================
class _FakeStreamReader(QObject):
    """Rejoue des lignes de fixture à ~30 ms, avec option `follow` (`-f`)."""

    line = Signal(str)
    done = Signal(int)

    def __init__(self, lines, follow, exit_code, stop_event: threading.Event):
        super().__init__()
        self._lines = lines
        self._follow = follow
        self._exit_code = exit_code
        self._stop = stop_event

    def run(self):
        for raw in self._lines:
            if self._stop.is_set():
                self._terminer(-1)
                return
            self.line.emit(raw.rstrip("\r"))
            self._stop.wait(0.03)  # ~30 ms, interruptible
        if self._follow:
            # Commande de suivi : reste « en cours » jusqu'à stop().
            while not self._stop.is_set():
                self._stop.wait(0.1)
            self._terminer(-1)
            return
        self._terminer(self._exit_code)

    def _terminer(self, code: int) -> None:
        """Même fin que le vrai lecteur : rattachement à l'interface, puis `done`."""
        _rendre_au_thread_principal(self)
        self.done.emit(code)


# ============================================================================
#                          SERVICE SSH FACTICE
# ============================================================================
class FakeSshService(QObject):
    """Même API que SshService, alimentée par les fixtures (mode --fake)."""

    state_changed = Signal(str)
    sudo_refuse = Signal()      # jamais émis en fake, mais l'API doit exister
    auth_refusee = Signal()     # idem : jamais émis en fake
    cle_hote_changee = Signal(str, str)  # idem : jamais émis en fake
    _async_ready = Signal(object, object)
    _progress_ready = Signal(object, object, object)
    _sftp_done_ready = Signal(object, bool, str)

    def __init__(self, config=None):
        super().__init__()
        self._config = config
        self._connected = False
        self._cible_connectee: tuple[str, int] | None = None
        self._pool = QThreadPool.globalInstance()
        self._live_streams: set = set()
        self._tunnel_mgr = SshTunnelManager()

        # None tant qu'on n'a pas demandé au serveur (voir `_detecter_root`).
        self._est_root = None
        # "" tant qu'on n'a pas demandé au serveur (voir `_detecter_ip_lan`).
        self._ip_lan = ""

        self._async_ready.connect(self._deliver_async)
        self._progress_ready.connect(self._deliver_progress)
        self._sftp_done_ready.connect(self._deliver_sftp_done)

    @property
    def est_root(self):
        """True/False une fois la connexion établie, None si on ne sait pas.

        Sert à `ui.helpers.preparer_sudo` : sur un compte déjà root, réclamer un
        mot de passe sudo n'aurait aucun sens. En cas de doute (None), on
        redemande — se tromper dans ce sens ne coûte qu'une saisie inutile.
        """
        return self._est_root

    @property
    def ip_lan(self) -> str:
        """IP LAN réelle du serveur factice une fois connu, "" si inconnue."""
        return self._ip_lan

    def cible_connectee(self) -> tuple[str, int] | None:
        """Même contrat que le service réel pour le contrôleur de redémarrage."""
        return self._cible_connectee if self.is_connected() else None

    # livraison thread UI (identique au service réel)
    def _deliver_async(self, on_done, result):
        if on_done is not None:
            on_done(result)

    def _deliver_progress(self, on_progress, done, total):
        if on_progress is not None:
            on_progress(done, total)

    def _deliver_sftp_done(self, on_done, ok, message):
        if on_done is not None:
            on_done(ok, message)

    # ------------------------------------------------------------ connexion
    def connect_to(self, host, port, user, key_path="", password=None):
        self.state_changed.emit("connexion")
        self._connected = True
        self._cible_connectee = (host, int(port))
        # Même détection que le service réel, pour que le chemin `sudo` soit
        # bien celui qu'on exerce en simulation (la fixture rend un UID non nul).
        _detecter_root(self)
        _detecter_ip_lan(self)
        self.state_changed.emit("connecté")

    def oublier_cle_hote(self, hostname: str) -> None:
        pass  # aucun magasin TOFU en simulation ; l'API doit exister

    def disconnect(self):
        self.stop_all_tunnels()
        self._connected = False
        self._cible_connectee = None
        self._est_root = None
        self._ip_lan = ""
        self.state_changed.emit("déconnecté")

    def is_connected(self) -> bool:
        return self._connected

    # ------------------------------------------------------------ tunnels SSH
    def start_tunnel(
        self,
        container_name: str,
        remote_port: int,
        preferred_local_port: int | None = None,
    ) -> int | None:
        pref = preferred_local_port if preferred_local_port is not None else remote_port
        local_port = find_free_local_port(pref)
        journal.cmd(_tunnel_ssh_command(self._config, local_port, remote_port))
        tunnel = FakeSshTunnel(local_port, remote_port, container_name)
        if tunnel.start():
            self._tunnel_mgr.add_tunnel(container_name, tunnel)
            return local_port
        return None

    def stop_tunnel(self, container_name: str) -> bool:
        return self._tunnel_mgr.stop_tunnel(container_name)

    def stop_all_tunnels(self) -> None:
        self._tunnel_mgr.stop_all()

    def is_tunnel_active(self, container_name: str) -> bool:
        return self._tunnel_mgr.is_active(container_name)

    def get_active_tunnel_port(self, container_name: str) -> int | None:
        return self._tunnel_mgr.get_local_port(container_name)

    # ------------------------------------------------------- correspondance
    @staticmethod
    def _match(cmd) -> tuple[bool, str, int]:
        """Retourne (trouvé, corps, code) selon la première fixture qui matche.

        Une commande peut aussi faire évoluer l'état simulé (brique 22 : après
        un `dist-upgrade`, le serveur factice n'a plus de mise à jour en
        attente) — c'est `appliquer_effets` qui en décide, pas ce module.
        """
        # L'enveloppe « deux secrets sur stdin » est mécanique : les fixtures
        # visent la commande telle qu'elle est écrite.
        cmd = sans_enveloppe_entree(cmd)
        for pattern, spec, code in FIXTURES:
            if re.search(pattern, cmd):
                corps = load_fixture_body(spec)
                appliquer_effets(cmd, code)
                return True, corps, code
        return False, "", 127

    # ------------------------------------------------------------ exécution
    def run(self, cmd, timeout=60, input_data=None, resume=None) -> CommandResult:
        # `input_data` (entrée standard, ex. passphrase) est ignoré en mode fake :
        # la correspondance se fait uniquement sur la commande. `resume` (brique
        # 70) ne change que la ligne de journal, ici comme dans le vrai service.
        start = time.monotonic()
        journal.cmd(f"$ {resume or cmd}")
        matched, body, code = self._match(cmd)
        duration = time.monotonic() - start
        if not matched:
            result = CommandResult(127, "", f"commande sans fixture: {cmd}", duration)
            journal.err(f"↳ commande sans fixture (code 127) en {duration:.2f} s")
            return result
        # Convention fake : une fixture qui échoue (code ≠ 0) livre son corps sur
        # stderr — comme un vrai serveur (stdout vide, message sur stderr).
        stdout = body if code == 0 else ""
        stderr = "" if code == 0 else body
        result = CommandResult(code, stdout, stderr, duration)
        if code == 0:
            journal.ok(f"↳ code {code} (réussite) en {duration:.2f} s")
        else:
            journal.err(f"↳ code {code} (échec) en {duration:.2f} s")
            detail = _court_stderr(stderr)
            if detail:
                journal.err(f"↳ {detail}")
        return result

    def run_async(self, cmd, on_done, timeout=60, input_data=None, resume=None):
        def work():
            result = self.run(cmd, timeout, input_data, resume)
            self._async_ready.emit(on_done, result)

        self._pool.start(_Runnable(work))

    @property
    def fichiers_factices(self) -> bool:
        """True : la page Fichiers (brique 78) utilise son espace de fichiers fictif.

        Capacité, pas `isinstance` : le service réel n'a pas l'attribut, la page
        lit `getattr(ssh, "fichiers_factices", False)`.
        """
        return True

    @property
    def supporte_interactif(self) -> bool:
        """False : simuler un dialogue demanderait des fixtures scénarisées.

        Décision actée de la brique 23 — la Console garde en `--fake` son
        comportement d'origine et masque sa zone de saisie. La bascule se fait
        sur CETTE capacité, jamais sur un `isinstance` ni sur l'option `--fake`.
        """
        return False

    def stream(self, cmd, input_data=None, interactif=False) -> StreamHandle:
        # `input_data` et `interactif` sont ignorés ici, comme dans `run` : la
        # correspondance se fait uniquement sur la commande. Les paramètres
        # existent pour que les services aient exactement la même signature.
        handle = StreamHandle()
        journal.cmd(f"$ {cmd}")
        matched, body, code = self._match(cmd)
        if matched:
            lines = body.splitlines()
        else:
            lines = [f"commande sans fixture: {cmd}"]
            code = 127
        # Pour Compose, les ``-f`` placés avant ``logs`` désignent les fichiers
        # YAML et non le suivi. La forme longue évite cette ambiguïté.
        follow = " --follow" in cmd or (
            "docker compose" not in cmd and " -f" in cmd
        )

        thread = QThread()
        reader = _FakeStreamReader(lines, follow, code, handle._stop_event)
        reader.moveToThread(thread)
        reader.line.connect(handle.line_received)
        reader.done.connect(handle._emit_finished)
        thread.started.connect(reader.run)
        reader.done.connect(thread.quit)
        thread.finished.connect(reader.deleteLater)
        thread.finished.connect(thread.deleteLater)
        handle._thread = thread
        handle._worker = reader
        _keep_stream_alive(self._live_streams, handle, thread, reader)
        thread.start()
        return handle

    # ------------------------------------------------------- flux en cours
    def has_live_streams(self) -> bool:
        """Un flux factice tourne-t-il encore ? (identique au service réel)."""
        return bool(self._live_streams)

    def stop_all_streams(self) -> None:
        """Stoppe tous les flux factices vivants (voir SshService.stop_all_streams)."""
        for handle, _thread, _reader in list(self._live_streams):
            try:
                handle.stop()
            except Exception:  # noqa: BLE001
                pass

    def attendre_fin_des_flux(self, timeout_ms: int = 2000) -> None:
        """Voir SshService.attendre_fin_des_flux."""
        _attendre_fin_des_flux(self._live_streams, timeout_ms)

    def sftp_get(self, remote, local, on_progress, on_done):
        handle = TransferHandle()

        def work():
            journal.cmd(f"$ sftp get {remote} → {local} (fake)")
            total = 1024 * 50  # 50 Ko simulés
            temporaire = local + ".part"
            try:
                parent = os.path.dirname(os.path.abspath(local))
                if parent:
                    os.makedirs(parent, exist_ok=True)
                chunk = total // 10
                with open(temporaire, "wb") as fh:
                    written = 0
                    for _ in range(10):
                        if handle.is_cancelled():
                            raise _TransferCancelled()
                        fh.write(b"0" * chunk)
                        written += chunk
                        self._progress_ready.emit(on_progress, written, total)
                        time.sleep(0.02)
                os.replace(temporaire, local)
                journal.ok(f"↳ téléchargement factice terminé : {local}")
                self._sftp_done_ready.emit(on_done, True, "")
            except _TransferCancelled:
                try:
                    os.remove(temporaire)
                except OSError:
                    pass
                self._sftp_done_ready.emit(on_done, False, "transfert annulé")
            except Exception as exc:  # noqa: BLE001
                self._sftp_done_ready.emit(on_done, False, str(exc))

        self._pool.start(_Runnable(work))
        return handle

    def sftp_put(self, local, remote, on_progress, on_done):
        handle = TransferHandle()

        def work():
            journal.cmd(f"$ sftp put {local} → {remote} (fake)")
            try:
                total = max(1, os.path.getsize(local))
                done = 0
                pas = max(1, total // 10)
                while done < total:
                    if handle.is_cancelled():
                        raise _TransferCancelled()
                    done = min(total, done + pas)
                    self._progress_ready.emit(on_progress, done, total)
                    time.sleep(0.02)
                self._sftp_done_ready.emit(on_done, True, "")
            except _TransferCancelled:
                self._sftp_done_ready.emit(on_done, False, "transfert annulé")
            except Exception as exc:  # noqa: BLE001
                self._sftp_done_ready.emit(on_done, False, str(exc))

        self._pool.start(_Runnable(work))
        return handle


# ============================================================================
#                               FABRIQUE
# ============================================================================
def make_ssh_service(fake: bool, config=None):
    """Fabrique le service adéquat : factice en --fake, réel sinon."""
    return FakeSshService(config) if fake else SshService(config)
