"""core/lien_web_console.py — lien vers une interface web qui survit à l'app.

La redirection habituelle (« Ouvrir l'interface web ») vit dans l'app, sur sa
connexion paramiko : elle meurt quand l'app se ferme. Ici, on confie la même
redirection (`ssh -L`, 127.0.0.1 des deux côtés) au client `ssh` du système,
dans une console à part (console Windows, ou terminal du bureau sous Linux). Le lien dure tant que cette fenêtre reste ouverte :
la fermer le coupe, un redémarrage du PC aussi.

Rien ne change côté serveur : l'interface d'administration écoute toujours sur
127.0.0.1 (décision du 12/10/2026), seule l'entrée locale de ce PC change de
propriétaire.

Sécurité :
- aucun secret ici : la clé est passée par son chemin, le mot de passe éventuel
  se tape dans la console ;
- la clé du serveur est ÉPINGLÉE : on écrit, dans un fichier dédié, la clé que
  l'app a déjà mémorisée (known_hosts.json) et `ssh` refuse toute autre clé
  (`StrictHostKeyChecking=yes`). Pas de « voulez-vous continuer ? » à valider
  à l'aveugle dans la console.
"""
from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import sys

from core.journal import journal
from core.terminal_externe import (
    TerminalIndisponible,
    aide_ssh_absent,
    construire_commande_ssh,
    est_linux,
    lancer_detache,
    terminal_linux,
)

# Nom du fichier known_hosts dédié, à côté de known_hosts.json (dossier de données).
NOM_KNOWN_HOSTS_LIEN = "known_hosts_lien_web"

# Types de clé d'hôte acceptés dans la ligne écrite : on ne recopie jamais une
# valeur inattendue dans un fichier que `ssh` va lire.
_TYPES_CLE = {
    "ssh-ed25519", "ssh-rsa", "rsa-sha2-256", "rsa-sha2-512",
    "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
}


def _normaliser(texte) -> str:
    """Texte lu d'un profil ou d'un JSON : espaces insécables et bords retirés."""
    return str(texte or "").replace(" ", " ").replace(" ", " ").strip()


def ligne_known_hosts(hote: str, port: int, entree: dict) -> str:
    """Ligne au format OpenSSH pour la clé mémorisée par l'app.

    `entree` est l'entrée de known_hosts.json : {"type": ..., "key": ...}.
    Port 22 : `hote type clé` ; autre port : `[hote]:port type clé` (syntaxe
    attendue par OpenSSH, sinon la clé ne correspond pas et ssh refuse).
    """
    hote = _normaliser(hote).lower()
    type_cle = _normaliser((entree or {}).get("type"))
    cle = _normaliser((entree or {}).get("key"))
    if not hote or type_cle not in _TYPES_CLE or not cle or any(c.isspace() for c in cle):
        raise TerminalIndisponible(
            "La clé du serveur mémorisée par l'app est illisible : reconnectez-vous "
            "puis réessayez."
        )
    nom = hote if int(port) == 22 else f"[{hote}]:{int(port)}"
    return f"{nom} {type_cle} {cle}"


def entree_cle_hote(known_hosts: dict, hote: str, port: int) -> dict | None:
    """Retrouve la clé mémorisée pour `hote:port` (clé du magasin TOFU de l'app).

    Comparaison normalisée (casse, espaces) : l'adresse tapée dans le profil et
    celle mémorisée peuvent différer d'une majuscule.
    """
    cible = f"{_normaliser(hote).lower()}:{int(port)}"
    for nom, entree in (known_hosts or {}).items():
        if _normaliser(nom).lower() == cible and isinstance(entree, dict):
            return entree
    return None


def construire_commande_lien(hote: str, port: int, utilisateur: str, cle: str,
                             port_local: int, port_distant: int,
                             fichier_known_hosts: str) -> list[str]:
    """Arguments de `ssh` (sans le programme) pour la redirection seule.

    - `-N` : aucune commande distante, la console ne sert qu'à tenir le lien ;
    - `-L 127.0.0.1:…` : l'entrée n'écoute que sur ce PC, jamais sur le réseau ;
    - `ExitOnForwardFailure` : si le port local est pris, ssh s'arrête au lieu
      de rester ouvert pour rien ;
    - `ServerAliveInterval` : après une veille ou une coupure, la fenêtre se
      ferme d'elle-même (~90 s) au lieu de rester accrochée à un lien mort.
    Les valeurs `-o` sont entre guillemets : ssh les découpe comme une ligne de
    configuration, et le dossier de données peut contenir des espaces.
    """
    port_local = int(port_local)
    port_distant = int(port_distant)
    if not (0 < port_local < 65536 and 0 < port_distant < 65536):
        raise TerminalIndisponible("Port de redirection invalide.")
    # Barres obliques : ssh lit « \\ » comme un échappement dans une valeur
    # entre guillemets ; Windows accepte « / » comme séparateur (sous Linux, le
    # chemin n'en contient de toute façon pas).
    chemin_kh = str(fichier_known_hosts).replace("\\", "/")
    options = [
        "-N",
        "-L", f"127.0.0.1:{port_local}:127.0.0.1:{port_distant}",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f'UserKnownHostsFile="{chemin_kh}"',
        "-o", "GlobalKnownHostsFile=none",
    ]
    # La cible (`-p`, `-i`, `-- user@hote`) et ses gardes viennent du terminal
    # externe : une seule façon de construire la destination.
    return options + construire_commande_ssh(hote, port, utilisateur, cle)


def ecrire_known_hosts_epingle(hote: str, port: int, known_hosts: dict,
                               dossier: str) -> str:
    """Écrit le fichier known_hosts dédié et rend son chemin.

    Refuse si l'app n'a pas (encore) de clé mémorisée pour ce serveur : sans
    elle, on ne saurait pas quoi épingler.
    """
    entree = entree_cle_hote(known_hosts, hote, port)
    if entree is None:
        raise TerminalIndisponible(
            "L'app ne connaît pas encore la clé de ce serveur : connectez-vous une "
            "fois normalement, puis réessayez."
        )
    chemin = os.path.join(dossier, NOM_KNOWN_HOSTS_LIEN)
    os.makedirs(dossier, exist_ok=True)
    with open(chemin, "w", encoding="utf-8", newline="\n") as fichier:
        fichier.write(ligne_known_hosts(hote, port, entree) + "\n")
    return chemin


def port_repond(port: int) -> bool:
    """Le lien répond-il déjà sur 127.0.0.1:port ? (connexion locale, immédiate)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", int(port))) == 0


class SuiviImpossible:
    """Remplace le `Popen` quand le terminal Linux rend la main tout de suite.

    Certains terminaux (Ptyxis, x-terminal-emulator…) confient la fenêtre à un
    processus déjà lancé : leur fin ne dit rien de la fenêtre. `poll()` répond
    donc toujours « encore ouverte » ; l'appelant attend que le port réponde,
    jusqu'à son délai maximum, sans jamais conclure à tort « fenêtre fermée ».
    """

    def __init__(self, processus):
        self.processus = processus

    def poll(self):
        return None


def lancer_lien_console(hote: str, port: int, utilisateur: str, cle: str,
                        port_local: int, port_distant: int,
                        fichier_known_hosts: str, *, ssh_exe: str | None = None):
    """Ouvre la console qui tient le lien. Rend un objet à `poll()` (fin de la fenêtre).

    Windows : toujours une console classique (pas Windows Terminal) : `wt` relit
    la ligne de commande et casserait les guillemets des options.
    Linux : le terminal du bureau (voir `core.terminal_externe.terminal_linux`).
    """
    if not est_linux() and sys.platform != "win32":
        raise TerminalIndisponible("Le lien dans une console n'est pas géré sur ce système.")
    ssh = ssh_exe if ssh_exe is not None else shutil.which("ssh")
    if not ssh:
        raise TerminalIndisponible(aide_ssh_absent())
    argv = [ssh, *construire_commande_lien(hote, port, utilisateur, cle, port_local,
                                           port_distant, fichier_known_hosts)]
    if est_linux():
        prefixe, fiable = terminal_linux()
        # Tracé pour la transparence (aucun secret dans cette ligne).
        journal.cmd("$ ssh " + shlex.join(argv[1:]))
        try:
            processus = lancer_detache([*prefixe, *argv])
        except OSError as exc:
            raise TerminalIndisponible(f"Impossible d'ouvrir la console : {exc}") from exc
        return processus if fiable else SuiviImpossible(processus)
    # Tracé pour la transparence (aucun secret dans cette ligne).
    journal.cmd("$ ssh " + subprocess.list2cmdline(argv[1:]))
    try:
        return subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE,
                                close_fds=True)
    except OSError as exc:
        raise TerminalIndisponible(f"Impossible d'ouvrir la console : {exc}") from exc
