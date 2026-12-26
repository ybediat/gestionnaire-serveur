import pytest

from core.terminal_externe import (
    TerminalIndisponible,
    commande_shell_conteneur,
    construire_commande_ssh,
    construire_lancement,
)


def test_commande_simple():
    assert construire_commande_ssh("srv", 22, "yannis") == [
        "-p", "22", "--", "yannis@srv"]


def test_commande_avec_cle():
    args = construire_commande_ssh("srv", 2222, "yannis", r"C:\k\id")
    assert args == ["-p", "2222", "-i", r"C:\k\id", "--", "yannis@srv"]


@pytest.mark.parametrize("hote,user", [("", "u"), ("h", ""), ("-oProxy=x", "u"),
                                       ("h", "-x")])
def test_parametres_invalides(hote, user):
    with pytest.raises(TerminalIndisponible):
        construire_commande_ssh(hote, 22, user)


def test_lancement_avec_windows_terminal():
    argv, nouvelle = construire_lancement("srv", 22, "u", ssh_exe="ssh.exe",
                                          wt_exe="wt.exe")
    assert argv[:2] == ["wt.exe", "ssh.exe"] and nouvelle is False


def test_lancement_sans_windows_terminal(monkeypatch):
    monkeypatch.setattr("core.terminal_externe.shutil.which", lambda _n: None)
    argv, nouvelle = construire_lancement("srv", 22, "u", ssh_exe="ssh.exe")
    assert argv[0] == "ssh.exe" and nouvelle is True


def test_ssh_absent(monkeypatch):
    monkeypatch.setattr("core.terminal_externe.shutil.which", lambda _n: None)
    with pytest.raises(TerminalIndisponible):
        construire_lancement("srv", 22, "u")


def test_shell_conteneur():
    cmd = commande_shell_conteneur("nextcloud-app-1")
    assert cmd.startswith("docker exec -it nextcloud-app-1 sh -c ")
    assert ";" not in cmd and "sudo" not in cmd


@pytest.mark.parametrize("nom", ["", "-x", "a b", "a;rm", "$(id)", "a'b"])
def test_shell_conteneur_nom_invalide(nom):
    with pytest.raises(TerminalIndisponible):
        commande_shell_conteneur(nom)


def test_commande_distante_force_un_pty():
    args = construire_commande_ssh("srv", 22, "u", "", "docker exec -it c sh")
    assert args == ["-p", "22", "-t", "--", "u@srv", "docker exec -it c sh"]


# ================================================= Linux (05/12/2026)
from core.terminal_externe import construire_lancement_linux, terminal_linux  # noqa: E402


def _which(*installes):
    chemins = {n: f"/usr/bin/{n}" for n in installes}
    return lambda nom: chemins.get(nom)


def test_terminal_du_bureau_en_premier():
    which = _which("gnome-terminal", "konsole", "xterm")
    assert terminal_linux(which, "KDE") == (["/usr/bin/konsole", "--nofork", "-e"], True)
    assert terminal_linux(which, "ubuntu:GNOME")[0][0] == "/usr/bin/gnome-terminal"


def test_terminal_par_defaut_sans_bureau_connu():
    prefixe, fiable = terminal_linux(_which("xterm", "x-terminal-emulator"), "")
    assert prefixe == ["/usr/bin/xterm", "-e"] and fiable is True


def test_alias_debian_en_dernier_recours_sans_suivi():
    assert terminal_linux(_which("x-terminal-emulator"), "") == (
        ["/usr/bin/x-terminal-emulator", "-e"], False)


def test_aucun_terminal():
    with pytest.raises(TerminalIndisponible):
        terminal_linux(_which(), "")


def test_lancement_linux_shell_conteneur(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "XFCE")
    which = _which("ssh", "xfce4-terminal", "xterm")
    argv, fiable = construire_lancement_linux(
        "srv", 22, "u", "/home/u/.ssh/id", commande_shell_conteneur("web"), which=which)
    assert argv[:4] == ["/usr/bin/xfce4-terminal", "--disable-server", "-x", "/usr/bin/ssh"]
    # La commande distante reste UN seul argument, passé tel quel à ssh.
    assert argv[-1] == commande_shell_conteneur("web") and fiable is True


def test_lancement_linux_sans_ssh():
    with pytest.raises(TerminalIndisponible, match="openssh"):
        construire_lancement_linux("srv", 22, "u", which=_which("xterm"))
