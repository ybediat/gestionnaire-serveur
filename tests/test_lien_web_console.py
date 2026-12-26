"""Lien web tenu par une console à part (core/lien_web_console.py)."""
import pytest

from core.lien_web_console import (
    NOM_KNOWN_HOSTS_LIEN,
    construire_commande_lien,
    ecrire_known_hosts_epingle,
    entree_cle_hote,
    ligne_known_hosts,
)
from core.terminal_externe import TerminalIndisponible

CLE = {"type": "ssh-ed25519", "key": "AAAAC3NzaC1lZDI1NTE5AAAAIabc"}


def test_ligne_port_22_et_autre_port():
    assert ligne_known_hosts("Srv.Local", 22, CLE) == f"srv.local ssh-ed25519 {CLE['key']}"
    assert ligne_known_hosts("10.0.0.2", 2222, CLE) == f"[10.0.0.2]:2222 ssh-ed25519 {CLE['key']}"


@pytest.mark.parametrize("entree", [
    {}, {"type": "inconnu", "key": "AAA"}, {"type": "ssh-ed25519", "key": ""},
    {"type": "ssh-ed25519", "key": "AAA\nmalin ssh-rsa BBB"},
])
def test_ligne_refuse_une_entree_douteuse(entree):
    with pytest.raises(TerminalIndisponible):
        ligne_known_hosts("srv", 22, entree)


def test_entree_retrouvee_malgre_casse_et_espaces():
    connues = {"Srv.Local:22": CLE, "autre:22": {"type": "ssh-rsa", "key": "X"}}
    assert entree_cle_hote(connues, " srv.local\u00a0", 22) == CLE
    assert entree_cle_hote(connues, "srv.local", 2222) is None


def test_commande_ecoute_seulement_en_local_et_epingle_la_cle():
    args = construire_commande_lien("srv", 2222, "yannis", r"C:\k\id", 8081, 81,
                                    r"E:\dossier avec espace\kh")
    assert args[0] == "-N"
    assert args[args.index("-L") + 1] == "127.0.0.1:8081:127.0.0.1:81"
    assert "StrictHostKeyChecking=yes" in args
    assert 'UserKnownHostsFile="E:/dossier avec espace/kh"' in args
    # La destination reste la dernière, après « -- ».
    assert args[-2:] == ["--", "yannis@srv"]
    assert args[args.index("-i") + 1] == r"C:\k\id"


def test_commande_sans_cle_laisse_ssh_demander_le_mot_de_passe():
    args = construire_commande_lien("srv", 22, "u", "", 9000, 9000, "kh")
    assert "-i" not in args


@pytest.mark.parametrize("local,distant", [(0, 80), (80, 70000)])
def test_ports_invalides(local, distant):
    with pytest.raises(TerminalIndisponible):
        construire_commande_lien("srv", 22, "u", "", local, distant, "kh")


def test_known_hosts_ecrit_ou_refuse(tmp_path):
    chemin = ecrire_known_hosts_epingle("srv", 22, {"srv:22": CLE}, str(tmp_path))
    assert chemin.endswith(NOM_KNOWN_HOSTS_LIEN)
    assert open(chemin, encoding="utf-8").read() == f"srv ssh-ed25519 {CLE['key']}\n"
    with pytest.raises(TerminalIndisponible):
        ecrire_known_hosts_epingle("inconnu", 22, {"srv:22": CLE}, str(tmp_path))


# ================================================= Linux (05/12/2026)
import core.lien_web_console as lien  # noqa: E402
import core.terminal_externe as te  # noqa: E402


class _Lance:
    """Remplace le lancement réel : mémorise la ligne de commande."""

    def __init__(self):
        self.argv = None

    def __call__(self, argv):
        self.argv = argv
        return "processus"


def _linux(monkeypatch, terminaux):
    monkeypatch.setattr(te, "est_linux", lambda: True)
    monkeypatch.setattr(lien, "est_linux", lambda: True)
    connus = {"ssh": "/usr/bin/ssh", **terminaux}
    monkeypatch.setattr(te.shutil, "which", lambda n: connus.get(n))
    monkeypatch.setattr(lien.shutil, "which", lambda n: connus.get(n))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
    lance = _Lance()
    monkeypatch.setattr(lien, "lancer_detache", lance)
    return lance


def test_lien_linux_dans_gnome_terminal(monkeypatch):
    lance = _linux(monkeypatch, {"gnome-terminal": "/usr/bin/gnome-terminal"})
    rendu = lien.lancer_lien_console("srv", 22, "u", "", 8081, 81, "/d/kh")
    assert rendu == "processus"                     # suivi fiable : le vrai Popen
    assert lance.argv[:4] == ["/usr/bin/gnome-terminal", "--wait", "--", "/usr/bin/ssh"]
    assert lance.argv[-2:] == ["--", "u@srv"]


def test_lien_linux_terminal_sans_suivi(monkeypatch):
    _linux(monkeypatch, {"x-terminal-emulator": "/usr/bin/x-terminal-emulator"})
    rendu = lien.lancer_lien_console("srv", 22, "u", "", 8081, 81, "/d/kh")
    # Jamais « fenêtre fermée » à tort : poll() répond toujours « ouverte ».
    assert isinstance(rendu, lien.SuiviImpossible) and rendu.poll() is None


def test_lien_linux_sans_ssh(monkeypatch):
    _linux(monkeypatch, {"xterm": "/usr/bin/xterm"})
    monkeypatch.setattr(lien.shutil, "which", lambda n: None)
    with pytest.raises(TerminalIndisponible, match="openssh"):
        lien.lancer_lien_console("srv", 22, "u", "", 8081, 81, "/d/kh")
