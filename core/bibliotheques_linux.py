"""core/bibliotheques_linux.py — vérifie, AVANT d'importer Qt, que les
bibliothèques système dont Qt a besoin sous Linux sont présentes.

Pourquoi : la version compilée embarque Qt mais pas les bibliothèques
graphiques du système (EGL, xcb…). S'il en manque une, Qt s'arrête sans
pouvoir ouvrir de fenêtre, et par double-clic l'utilisateur ne voit rien.
Ce module ne dépend PAS de Qt : il essaie de charger chaque bibliothèque avec
ctypes, puis prévient par une boîte de dialogue du bureau (zenity, kdialog…),
une notification, et toujours sur stderr.

Point d'entrée : `verifier_ou_quitter()`, appelé tout en haut de `main.py`.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
from typing import Callable, Dict, Iterable, List, Optional

# Nom de fichier → paquet, par famille de distribution. Une valeur absente
# veut dire « paquet inconnu » : le nom de fichier sera alors cité seul.
# Les bibliothèques de base (libc, glib, zlib…) sont toujours là sur un bureau
# Linux : inutile de les vérifier.
PAQUETS: Dict[str, Dict[str, str]] = {
    # --- Communes : QtGui / QtWidgets les chargent quelle que soit la plateforme.
    "libEGL.so.1":            {"apt": "libegl1", "dnf": "libglvnd-egl", "pacman": "libglvnd", "zypper": "libEGL1"},
    "libGL.so.1":             {"apt": "libgl1", "dnf": "libglvnd-glx", "pacman": "libglvnd", "zypper": "libGL1"},
    "libxkbcommon.so.0":      {"apt": "libxkbcommon0", "dnf": "libxkbcommon", "pacman": "libxkbcommon", "zypper": "libxkbcommon0"},
    "libfontconfig.so.1":     {"apt": "libfontconfig1", "dnf": "fontconfig", "pacman": "fontconfig", "zypper": "libfontconfig1"},
    "libfreetype.so.6":       {"apt": "libfreetype6", "dnf": "freetype", "pacman": "freetype2", "zypper": "libfreetype6"},
    "libdbus-1.so.3":         {"apt": "libdbus-1-3", "dnf": "dbus-libs", "pacman": "dbus", "zypper": "libdbus-1-3"},
    "libX11.so.6":            {"apt": "libx11-6", "dnf": "libX11", "pacman": "libx11", "zypper": "libX11-6"},
    "libxcb.so.1":            {"apt": "libxcb1", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb1"},
    # --- Plateforme X11 (xcb) : souvent absentes d'une installation neuve.
    "libX11-xcb.so.1":        {"apt": "libx11-xcb1", "dnf": "libX11-xcb", "pacman": "libx11", "zypper": "libX11-xcb1"},
    "libxkbcommon-x11.so.0":  {"apt": "libxkbcommon-x11-0", "dnf": "libxkbcommon-x11", "pacman": "libxkbcommon-x11", "zypper": "libxkbcommon-x11-0"},
    "libxcb-cursor.so.0":     {"apt": "libxcb-cursor0", "dnf": "xcb-util-cursor", "pacman": "xcb-util-cursor", "zypper": "libxcb-cursor0"},
    "libxcb-icccm.so.4":      {"apt": "libxcb-icccm4", "dnf": "xcb-util-wm", "pacman": "xcb-util-wm", "zypper": "libxcb-icccm4"},
    "libxcb-keysyms.so.1":    {"apt": "libxcb-keysyms1", "dnf": "xcb-util-keysyms", "pacman": "xcb-util-keysyms", "zypper": "libxcb-keysyms1"},
    "libxcb-image.so.0":      {"apt": "libxcb-image0", "dnf": "xcb-util-image", "pacman": "xcb-util-image", "zypper": "libxcb-image0"},
    "libxcb-render-util.so.0": {"apt": "libxcb-render-util0", "dnf": "xcb-util-renderutil", "pacman": "xcb-util-renderutil", "zypper": "libxcb-render-util0"},
    "libxcb-util.so.1":       {"apt": "libxcb-util1", "dnf": "xcb-util", "pacman": "xcb-util", "zypper": "libxcb-util1"},
    "libxcb-randr.so.0":      {"apt": "libxcb-randr0", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-randr0"},
    "libxcb-shape.so.0":      {"apt": "libxcb-shape0", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-shape0"},
    "libxcb-xkb.so.1":        {"apt": "libxcb-xkb1", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-xkb1"},
    "libxcb-shm.so.0":        {"apt": "libxcb-shm0", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-shm0"},
    "libxcb-sync.so.1":       {"apt": "libxcb-sync1", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-sync1"},
    "libxcb-xfixes.so.0":     {"apt": "libxcb-xfixes0", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-xfixes0"},
    "libxcb-render.so.0":     {"apt": "libxcb-render0", "dnf": "libxcb", "pacman": "libxcb", "zypper": "libxcb-render0"},
    # --- Plateforme Wayland.
    "libwayland-client.so.0": {"apt": "libwayland-client0", "dnf": "libwayland-client", "pacman": "wayland", "zypper": "libwayland-client0"},
    "libwayland-cursor.so.0": {"apt": "libwayland-cursor0", "dnf": "libwayland-cursor", "pacman": "wayland", "zypper": "libwayland-cursor0"},
}

COMMUNES = ["libEGL.so.1", "libGL.so.1", "libxkbcommon.so.0", "libfontconfig.so.1",
            "libfreetype.so.6", "libdbus-1.so.3", "libX11.so.6", "libxcb.so.1"]
XCB = ["libX11-xcb.so.1", "libxkbcommon-x11.so.0", "libxcb-cursor.so.0",
       "libxcb-icccm.so.4", "libxcb-keysyms.so.1", "libxcb-image.so.0",
       "libxcb-render-util.so.0", "libxcb-util.so.1", "libxcb-randr.so.0",
       "libxcb-shape.so.0", "libxcb-xkb.so.1", "libxcb-shm.so.0",
       "libxcb-sync.so.1", "libxcb-xfixes.so.0", "libxcb-render.so.0"]
WAYLAND = ["libwayland-client.so.0", "libwayland-cursor.so.0"]

# Commande d'installation par famille (les paquets sont ajoutés à la fin).
COMMANDES = {"apt": "sudo apt install", "dnf": "sudo dnf install",
             "pacman": "sudo pacman -S", "zypper": "sudo zypper install"}

TITRE = "Gestionnaire Serveur"


def _norm(texte: Optional[str]) -> str:
    """Valeur normalisée : minuscules, sans espaces parasites ni guillemets."""
    return (texte or "").replace("\u00a0", " ").strip().strip('"').strip("'").strip().lower()


def dossiers_application() -> List[str]:
    """Dossiers où la version compilée peut embarquer ses propres bibliothèques.

    ctypes ne cherche que dans les dossiers du système, alors que Qt trouve
    aussi celles posées à côté de l'exécutable (Nuitka) : sans ce repli, une
    bibliothèque embarquée serait déclarée manquante à tort.
    """
    dossiers = [os.path.dirname(os.path.abspath(sys.executable))]
    principal = getattr(sys.modules.get("__main__"), "__file__", None)
    if principal:
        dossiers.append(os.path.dirname(os.path.abspath(principal)))
    return list(dict.fromkeys(dossiers))  # sans doublon, ordre gardé


def bibliotheque_disponible(nom: str, dossiers: Optional[Iterable[str]] = None) -> bool:
    """True si le système, ou le dossier de l'application, fournit cette
    bibliothèque partagée."""
    try:
        ctypes.CDLL(nom)
        return True
    except OSError:
        pass
    for dossier in (dossiers_application() if dossiers is None else dossiers):
        chemin = os.path.join(dossier, nom)
        if os.path.isfile(chemin):
            try:
                ctypes.CDLL(chemin)
                return True
            except OSError:
                continue
    return False


def plateformes_candidates(env: Dict[str, str]) -> List[str]:
    """Plateformes Qt que Qt essaiera, dans l'ordre, d'après l'environnement.

    Reprend la règle de Qt 6 : QT_QPA_PLATFORM l'emporte (liste séparée par
    « ; », options après « : ») ; sinon, une session Wayland essaie wayland
    puis xcb, toute autre session essaie xcb.
    """
    demande = _norm(env.get("QT_QPA_PLATFORM"))
    if demande:
        return [p.split(":", 1)[0].strip() for p in demande.split(";") if p.strip()]
    if _norm(env.get("XDG_SESSION_TYPE")) == "wayland" or _norm(env.get("WAYLAND_DISPLAY")):
        return ["wayland", "xcb"]
    return ["xcb"]


def bibliotheques_manquantes(env: Dict[str, str],
                             disponible: Callable[[str], bool] = bibliotheque_disponible
                             ) -> List[str]:
    """Bibliothèques à installer pour que Qt puisse ouvrir une fenêtre.

    Vide si tout va bien. Les communes sont toujours exigées ; pour la
    plateforme, il suffit qu'UNE des candidates soit complète. Si aucune ne
    l'est, on cite celles de la dernière candidate graphique (xcb en général,
    celle sur laquelle Qt finit par se rabattre).
    """
    cache: Dict[str, bool] = {}

    def ok(nom: str) -> bool:
        if nom not in cache:
            cache[nom] = disponible(nom)
        return cache[nom]

    manquantes = [n for n in COMMUNES if not ok(n)]
    besoins = {"xcb": XCB, "wayland": WAYLAND}
    candidates = [p for p in plateformes_candidates(env) if p in besoins]
    if candidates:
        par_plateforme = {p: [n for n in besoins[p] if not ok(n)] for p in candidates}
        if all(par_plateforme[p] for p in candidates):
            manquantes += par_plateforme[candidates[-1]]
    # offscreen, minimal, vnc… : rien de plus à vérifier.
    return manquantes


def famille_distribution(contenu_os_release: str) -> Optional[str]:
    """Famille de gestionnaire de paquets (apt / dnf / pacman / zypper) d'après
    /etc/os-release, ou None si inconnue."""
    ids: List[str] = []
    for ligne in contenu_os_release.splitlines():
        cle, _, valeur = ligne.partition("=")
        if _norm(cle) in ("id", "id_like"):
            ids += _norm(valeur).split()
    for i in ids:
        if i in ("debian", "ubuntu", "linuxmint", "pop", "elementary", "raspbian"):
            return "apt"
        if i in ("fedora", "rhel", "centos", "rocky", "almalinux"):
            return "dnf"
        if i in ("arch", "manjaro", "endeavouros"):
            return "pacman"
        if i in ("opensuse", "suse", "sles") or i.startswith("opensuse"):
            return "zypper"
    return None


def commande_installation(manquantes: Iterable[str], famille: Optional[str]) -> Optional[str]:
    """Commande qui installe les paquets manquants, ou None si la famille
    ou un paquet est inconnu."""
    if famille not in COMMANDES:
        return None
    paquets: List[str] = []
    for nom in manquantes:
        paquet = PAQUETS.get(nom, {}).get(famille)
        if not paquet:
            return None
        if paquet not in paquets:
            paquets.append(paquet)
    return f"{COMMANDES[famille]} {' '.join(paquets)}" if paquets else None


def message_manquantes(manquantes: List[str], famille: Optional[str]) -> str:
    """Texte rédigé pour l'utilisateur (sans jargon interne)."""
    lignes = [
        "L'application ne peut pas s'ouvrir : il manque des bibliothèques "
        "graphiques sur ce PC.",
        "",
        "Fichiers introuvables : " + ", ".join(manquantes),
        "",
    ]
    commande = commande_installation(manquantes, famille)
    if commande:
        lignes += ["Pour les installer, tapez dans un terminal :", "", commande, ""]
    else:
        lignes += ["Installez les paquets de votre distribution qui fournissent "
                   "ces fichiers.", ""]
    lignes.append("Relancez ensuite l'application.")
    return "\n".join(lignes)


def afficher_alerte(texte: str, env: Optional[Dict[str, str]] = None) -> None:
    """Prévient l'utilisateur SANS Qt : stderr, puis la première boîte de
    dialogue disponible (zenity, kdialog, yad, xmessage), sinon une
    notification (notify-send). Ne lève jamais."""
    print(f"\n[{TITRE}] {texte}\n", file=sys.stderr, flush=True)
    env = dict(os.environ if env is None else env)
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return  # pas de bureau : stderr suffit
    # Le texte contient des accents. Dans une locale non UTF-8 (C/POSIX), GLib
    # refuse un argument non ASCII et zenity quitte aussitôt (code 255). Python
    # lancé normalement corrige la locale de lui-même (PEP 538), la version
    # compilée non : on impose une locale UTF-8 aux programmes lancés ici.
    locale_active = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
    if "utf8" not in _norm(locale_active).replace("-", ""):
        env["LC_ALL"] = "C.UTF-8"
    essais = [
        ["zenity", "--error", "--no-wrap", "--no-markup", f"--title={TITRE}", f"--text={texte}"],
        ["kdialog", "--title", TITRE, "--error", texte],
        ["yad", "--error", f"--title={TITRE}", f"--text={texte}", "--button=OK"],
        ["xmessage", "-center", texte],
        ["notify-send", "-u", "critical", TITRE, texte],
    ]
    for commande in essais:
        if not shutil.which(commande[0]):
            continue
        try:
            # Arguments en liste, sans shell : le texte n'est jamais interprété.
            # --no-markup : zenity n'interprète pas le texte comme du balisage.
            subprocess.run(commande, env=env, timeout=600,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception:
            continue


def _lire_os_release() -> str:
    for chemin in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            with open(chemin, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            continue
    return ""


def verifier_ou_quitter() -> None:
    """Sous Linux : si une bibliothèque manque, prévient et quitte (code 1).
    Ne fait rien ailleurs, ni si tout est présent."""
    if not sys.platform.startswith("linux"):
        return
    manquantes = bibliotheques_manquantes(dict(os.environ))
    if not manquantes:
        return
    afficher_alerte(message_manquantes(manquantes, famille_distribution(_lire_os_release())))
    sys.exit(1)
