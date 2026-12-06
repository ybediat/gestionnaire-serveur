"""core/terminal_externe.py — ouvre un vrai terminal connecté au serveur.

La console intégrée exécute « une commande → un résultat » : pas de shell qui
persiste (`cd`), pas de programmes plein écran. Pour ces cas, on délègue au client
`ssh` du système dans une fenêtre à part :
- Windows : Windows Terminal si présent, sinon une console classique ;
- Linux : l'émulateur de terminal du bureau (GNOME Terminal, Konsole, Xfce…),
  cherché dans `_TERMINAUX_LINUX`. macOS n'est pas géré.

Aucun secret ne passe par ici : le mot de passe éventuel se tape dans la fenêtre.
La session n'est PAS tracée par le journal (elle ne passe pas par `SshService`).
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys


class TerminalIndisponible(Exception):
    """Pas de client `ssh` utilisable, ou paramètres de connexion invalides."""


# Émulateurs de terminal Linux, dans l'ordre de préférence par défaut :
# (programme, arguments placés AVANT la commande à lancer, suivi fiable).
# « Suivi fiable » : le processus lancé dure autant que la fenêtre. Sans les
# options choisies ici, GNOME Terminal et Xfce confient la fenêtre à un serveur
# déjà lancé et rendent la main tout de suite : l'app croirait la fenêtre fermée.
# Pour les derniers de la liste, on ne sait pas l'empêcher : suivi non fiable.
# La commande est toujours passée en liste d'arguments (jamais une chaîne
# relue par un shell) : aucun souci de guillemets.
_TERMINAUX_LINUX = (
    ("gnome-terminal", ["--wait", "--"], True),
    ("konsole", ["--nofork", "-e"], True),
    ("xfce4-terminal", ["--disable-server", "-x"], True),
    ("kitty", [], True),
    ("alacritty", ["-e"], True),
    ("foot", [], True),
    ("xterm", ["-e"], True),
    ("ptyxis", ["--new-window", "--"], False),   # GNOME récent (Ubuntu 25.10…)
    ("kgx", ["--"], False),                      # « Console » de GNOME
    ("mate-terminal", ["-x"], False),
    ("x-terminal-emulator", ["-e"], False),      # alias Debian/Ubuntu, cible inconnue
)

# Bureau courant (variable XDG_CURRENT_DESKTOP, normalisée) → terminal à essayer
# en premier : celui du bureau, que l'utilisateur connaît déjà.
_TERMINAL_DU_BUREAU = {
    "kde": "konsole",
    "xfce": "xfce4-terminal",
    "gnome": "gnome-terminal",
    "unity": "gnome-terminal",
    "cinnamon": "gnome-terminal",
    "mate": "mate-terminal",
}

_AIDE_SSH_ABSENT_WINDOWS = (
    "Le client « ssh » de Windows est introuvable (Paramètres → "
    "Applications → Fonctionnalités facultatives → Client OpenSSH)."
)
_AIDE_SSH_ABSENT_LINUX = (
    "Le client « ssh » est introuvable : installez le paquet « openssh-client » "
    "(Debian, Ubuntu) ou « openssh » (Fedora, Arch)."
)


def aide_ssh_absent() -> str:
    """Message quand `ssh` manque, selon le système (même test que le lancement)."""
    return _AIDE_SSH_ABSENT_LINUX if est_linux() else _AIDE_SSH_ABSENT_WINDOWS


def est_linux() -> bool:
    """Linux (et BSD) : bureau libre avec un émulateur de terminal. Pas macOS."""
    return sys.platform not in ("win32", "darwin")


def terminal_linux(which=None, bureau: str | None = None) -> tuple[list[str], bool]:
    """Préfixe de lancement du terminal Linux trouvé, et « suivi fiable ».

    Rend `(argv_avant_commande, suivi_fiable)`, par exemple
    `(["/usr/bin/gnome-terminal", "--wait", "--"], True)`. Le terminal du bureau
    courant passe en premier. Lève `TerminalIndisponible` si aucun n'est installé.
    """
    which = which or shutil.which   # résolu à l'appel (remplaçable en test)
    if bureau is None:
        bureau = os.environ.get("XDG_CURRENT_DESKTOP", "")
    # XDG_CURRENT_DESKTOP peut valoir « ubuntu:GNOME » : on regarde chaque partie.
    parties = [p.strip().lower() for p in bureau.replace("\u00a0", " ").split(":")]
    preferes = [_TERMINAL_DU_BUREAU[p] for p in parties if p in _TERMINAL_DU_BUREAU]
    ordre = sorted(_TERMINAUX_LINUX,
                   key=lambda t: 0 if t[0] in preferes else 1)   # tri stable
    for nom, avant, fiable in ordre:
        chemin = which(nom)
        if chemin:
            return [chemin, *avant], fiable
    raise TerminalIndisponible(
        "Aucun émulateur de terminal trouvé (GNOME Terminal, Konsole, Xfce "
        "Terminal, xterm…) : installez-en un pour utiliser ce bouton."
    )


_NOM_CONTENEUR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def commande_shell_conteneur(nom: str) -> str:
    """Commande distante : shell interactif (bash sinon sh) dans un conteneur.

    Pas de `sudo` : le compte SSH est dans le groupe `docker`. Pas de point-virgule
    (Windows Terminal le lirait comme séparateur de commandes).
    """
    if not _NOM_CONTENEUR.fullmatch(nom or ""):
        raise TerminalIndisponible(f"Nom de conteneur invalide : {nom!r}.")
    choix = "command -v bash >/dev/null 2>&1 && exec bash || exec sh"
    return f"docker exec -it {nom} sh -c {shlex.quote(choix)}"


def construire_commande_ssh(hote: str, port: int, utilisateur: str,
                            cle: str = "", commande_distante: str = "") -> list[str]:
    """Arguments de `ssh` pour la cible donnée (sans le programme `ssh` lui-même).

    Avec `commande_distante`, on force un pseudo-terminal (`-t`) : sans lui,
    `docker exec -it` refuse de démarrer.
    """
    hote = (hote or "").strip()
    utilisateur = (utilisateur or "").strip()
    if not hote or not utilisateur:
        raise TerminalIndisponible("Hôte ou utilisateur SSH manquant.")
    # Un hôte ou un nom d'utilisateur commençant par « - » serait lu comme une
    # option par ssh : on refuse plutôt que de s'en remettre au « -- » seul.
    if hote.startswith("-") or utilisateur.startswith("-"):
        raise TerminalIndisponible("Hôte ou utilisateur SSH invalide.")
    args = ["-p", str(int(port))]
    if cle and cle.strip():
        args += ["-i", cle.strip()]
    if commande_distante:
        args.append("-t")
    args += ["--", f"{utilisateur}@{hote}"]
    if commande_distante:
        args.append(commande_distante)
    return args


def construire_lancement(hote: str, port: int, utilisateur: str, cle: str = "",
                         commande_distante: str = "",
                         *, ssh_exe: str | None = None,
                         wt_exe: str | None = None) -> tuple[list[str], bool]:
    """Ligne de commande complète et « nouvelle console requise ».

    Rend `(argv, nouvelle_console)` : avec Windows Terminal, c'est lui qui ouvre
    la fenêtre ; sans, il faut demander une console neuve à `CreateProcess`.
    """
    ssh = ssh_exe if ssh_exe is not None else shutil.which("ssh")
    if not ssh:
        raise TerminalIndisponible(_AIDE_SSH_ABSENT_WINDOWS)
    argv = [ssh, *construire_commande_ssh(hote, port, utilisateur, cle,
                                          commande_distante)]
    wt = wt_exe if wt_exe is not None else shutil.which("wt")
    if wt:
        return [wt, *argv], False
    return argv, True


def construire_lancement_linux(hote: str, port: int, utilisateur: str, cle: str = "",
                               commande_distante: str = "",
                               *, ssh_exe: str | None = None,
                               which=None) -> tuple[list[str], bool]:
    """Ligne de commande complète sous Linux, et « suivi fiable » (voir plus haut)."""
    which = which or shutil.which
    ssh = ssh_exe if ssh_exe is not None else which("ssh")
    if not ssh:
        raise TerminalIndisponible(_AIDE_SSH_ABSENT_LINUX)
    prefixe, fiable = terminal_linux(which)
    return [*prefixe, ssh, *construire_commande_ssh(
        hote, port, utilisateur, cle, commande_distante)], fiable


def lancer_detache(argv: list[str]) -> subprocess.Popen:
    """Lance une fenêtre de terminal Linux, indépendante de l'app.

    `start_new_session` : la fenêtre ne reçoit pas les signaux destinés à l'app
    (fermeture du terminal d'où l'app a été lancée, Ctrl+C…) et lui survit.
    """
    return subprocess.Popen(argv, close_fds=True, start_new_session=True,
                            stdin=subprocess.DEVNULL)


def ouvrir_terminal(hote: str, port: int, utilisateur: str, cle: str = "",
                    commande_distante: str = "") -> None:
    """Ouvre la fenêtre. Ne bloque pas ; lève `TerminalIndisponible` sinon."""
    if est_linux():
        argv, _fiable = construire_lancement_linux(
            hote, port, utilisateur, cle, commande_distante)
        try:
            lancer_detache(argv)
        except OSError as exc:
            raise TerminalIndisponible(f"Impossible d'ouvrir le terminal : {exc}") from exc
        return
    if sys.platform != "win32":
        raise TerminalIndisponible("Le terminal externe n'est pas géré sur ce système.")
    argv, nouvelle_console = construire_lancement(
        hote, port, utilisateur, cle, commande_distante)
    flags = subprocess.CREATE_NEW_CONSOLE if nouvelle_console else 0
    try:
        subprocess.Popen(argv, creationflags=flags, close_fds=True)
    except OSError as exc:
        raise TerminalIndisponible(f"Impossible d'ouvrir le terminal : {exc}") from exc


def ouvrir_terminal_session(ssh, config, commande_distante: str = "") -> None:
    """Ouvre un terminal sur la cible de la session SSH en cours.

    Hôte et port viennent de la connexion réellement établie (adresse de repli
    comprise) ; utilisateur et clé, du profil. Lève `TerminalIndisponible` si on
    n'est pas connecté.
    """
    cible = getattr(ssh, "cible_connectee", lambda: None)()
    if not cible:
        raise TerminalIndisponible("Non connecté au serveur : rien à ouvrir.")
    ouvrir_terminal(cible[0], cible[1], config.get("user") or "",
                    config.get("key_path") or "", commande_distante)
