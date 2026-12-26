"""core/elevation.py — écriture élevée d'un fichier protégé (UAC ou pkexec).

Approche « n'élever qu'une copie » (voir la discussion brique hosts) : le contenu
final est calculé SANS droits par la logique testée de `core.hosts_local`, écrit
dans un fichier temporaire, puis UNE seule commande de copie est élevée via UAC.
Aucun de notre code Python n'est ré-exécuté en administrateur — la partie non
testable se réduit à l'appel `ShellExecuteEx` ci-dessous.

Windows : invite UAC (`ShellExecuteEx`, verbe « runas »), par nature NON
couverte par pytest / `--fake`. Linux : `pkexec` (polkit), qui affiche la
fenêtre de mot de passe du bureau ; la ligne de commande lancée est construite
par `commande_pkexec`, testée. Dans les deux cas, la surface élevée est gardée
aussi petite que possible, et toute la logique de fusion/backup reste dans
`hosts_local`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

# Codes d'erreur rendus à l'appelant (None = succès).
ERREUR_ANNULE = "annule"   # l'utilisateur a refusé l'invite UAC
ERREUR_ECHEC = "echec"     # lancement impossible, ou vérification post-copie ratée

# GetLastError renvoyé par ShellExecuteEx quand l'UAC est refusé.
_ERROR_CANCELLED = 1223
# fMask : garder le handle du processus ouvert pour l'attendre.
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SW_HIDE = 0
_WAIT_TIMEOUT_MS = 60000

# pkexec : codes de sortie documentés (man pkexec) quand la commande n'a pas pu
# être lancée en root. 126 = autorisation refusée ou fenêtre fermée.
_PKEXEC_REFUS = 126
# Le temps de taper le mot de passe dans la fenêtre du bureau.
_PKEXEC_DELAI_S = 180

# Script élevé sous Linux, en arguments positionnels ($1 = fichier, $2 = contenu
# préparé) : aucun chemin n'est collé dans le texte du script, donc rien à
# échapper. Copie de sûreté `<fichier>.bak` (son échec ne bloque pas, comme
# sous Windows), puis `cat >` : le fichier garde son propriétaire et ses droits.
_SCRIPT_PKEXEC = 'cp -p -- "$1" "$1.bak" 2>/dev/null; cat -- "$2" > "$1"'


def _est_windows() -> bool:
    return os.name == "nt"


def elevation_disponible() -> bool:
    """Une écriture élevée peut-elle être proposée sur ce système ?

    Windows : toujours (UAC). Linux : si `pkexec` est installé. Sans agent
    polkit (session sans bureau), pkexec échouera quand même : l'appelant
    présente alors l'échec et la solution « Copier le bloc ».
    """
    if _est_windows():
        return True
    return sys.platform != "darwin" and shutil.which("pkexec") is not None


def commande_pkexec(chemin: str, temporaire: str, pkexec: str = "pkexec") -> list[str]:
    """Ligne de commande pkexec : `sh -c <script> sh <fichier> <contenu préparé>`.

    `/bin/sh` en chemin absolu : pkexec l'exige et ne cherche pas dans le PATH.
    """
    return [pkexec, "/bin/sh", "-c", _SCRIPT_PKEXEC, "sh", chemin, temporaire]


def _ecrire_avec_pkexec(chemin: str, texte_final: str) -> str | None:
    """Pendant Linux de l'UAC : même contrat que `ecrire_avec_elevation`."""
    pkexec = shutil.which("pkexec")
    if not pkexec:
        return ERREUR_ECHEC
    fd, temporaire = tempfile.mkstemp(prefix="gs-hosts-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as sortie:
            sortie.write(texte_final)
        try:
            resultat = subprocess.run(
                commande_pkexec(chemin, temporaire, pkexec),
                stdin=subprocess.DEVNULL, capture_output=True,
                timeout=_PKEXEC_DELAI_S,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ERREUR_ECHEC
        if resultat.returncode == _PKEXEC_REFUS:
            return ERREUR_ANNULE
        # Même vérification que sous Windows : relecture non privilégiée.
        from core import hosts_local

        if hosts_local.lire(chemin).splitlines() == texte_final.splitlines():
            return None
        return ERREUR_ECHEC
    finally:
        try:
            os.unlink(temporaire)
        except OSError:
            pass


def ecrire_avec_elevation(chemin: str, texte_final: str) -> str | None:
    """Écrit `texte_final` dans `chemin` via une élévation UAC (bloquant).

    En une seule commande élevée : copie de sûreté `<chemin>.bak`, puis
    remplacement du fichier par le contenu préparé. Le succès est confirmé en
    RELISANT le fichier (lecture non privilégiée), ce qui évite d'avoir à
    interpréter finement le code de retour de la copie.

    Retourne None si tout s'est bien passé, sinon `ERREUR_ANNULE` (UAC refusé)
    ou `ERREUR_ECHEC`. À appeler hors du thread d'interface : `ShellExecuteEx`
    (comme `pkexec` sous Linux) bloque tant que l'invite est affichée.
    """
    if not _est_windows():
        if elevation_disponible():
            return _ecrire_avec_pkexec(chemin, texte_final)
        return ERREUR_ECHEC

    import ctypes
    from ctypes import wintypes

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    # Typage explicite des handles : sur 64 bits, un retour c_int par défaut
    # tronquerait le handle et l'attente porterait sur une poignée invalide.
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    fd, temporaire = tempfile.mkstemp(
        dir=tempfile.gettempdir(), prefix="gs-hosts-", suffix=".txt"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as sortie:
            sortie.write(texte_final)

        # « & » : la sauvegarde ne doit pas empêcher le remplacement si elle
        # échoue (fichier absent la première fois, par exemple).
        parametres = (
            f'/c copy /Y "{chemin}" "{chemin}.bak" & '
            f'copy /Y "{temporaire}" "{chemin}"'
        )

        infos = _SHELLEXECUTEINFOW()
        infos.cbSize = ctypes.sizeof(infos)
        infos.fMask = _SEE_MASK_NOCLOSEPROCESS
        infos.lpVerb = "runas"          # c'est ce verbe qui déclenche l'UAC
        infos.lpFile = "cmd.exe"
        infos.lpParameters = parametres
        infos.nShow = _SW_HIDE

        if not shell32.ShellExecuteExW(ctypes.byref(infos)):
            code = ctypes.get_last_error()
            return ERREUR_ANNULE if code == _ERROR_CANCELLED else ERREUR_ECHEC

        if infos.hProcess:
            kernel32.WaitForSingleObject(infos.hProcess, _WAIT_TIMEOUT_MS)
            kernel32.CloseHandle(infos.hProcess)

        # Vérification par relecture : `splitlines()` neutralise l'écart de fins
        # de ligne (CRLF sur disque, « \n » en mémoire).
        from core import hosts_local

        if hosts_local.lire(chemin).splitlines() == texte_final.splitlines():
            return None
        return ERREUR_ECHEC
    finally:
        try:
            os.unlink(temporaire)
        except OSError:
            pass
