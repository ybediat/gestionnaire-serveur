"""Relecture bêta lot 4 (robustesse) : garde-fous des correctifs G1, M4-M7, O2, O5, O6."""
import socket
from datetime import datetime

import paramiko
import pytest

from core import diagnostic
from core.cles_ssh import _RE_SID
from core.coffre_cle import CleTunnel, verdict_second
from core.config import Config
from core.ssh import (
    CommandResult,
    FakeSshService,
    _message_echec_connexion,
    commande_groupee,
    filtrer_ansi,
    message_delai_depasse,
    parties_groupees,
    separer_groupe,
)
from core.tailles import taille_lisible
from core.texte import normaliser_comparaison
from core.updates import build_compose_pull_cmd


# --- M4 : messages de connexion compréhensibles ----------------------------

def test_connexion_refusee_dit_refusee():
    exc = paramiko.ssh_exception.NoValidConnectionsError(
        {("10.0.0.5", 22): ConnectionRefusedError(111, "refused")})
    assert "refusée" in _message_echec_connexion(exc)


def test_connexion_injoignable_sans_errno_none():
    exc = paramiko.ssh_exception.NoValidConnectionsError(
        {("10.0.0.5", 22): OSError(113, "No route to host")})
    message = _message_echec_connexion(exc)
    assert "Errno None" not in message
    assert "injoignable" in message


def test_nom_introuvable():
    exc = socket.gaierror(-2, "Name or service not known")
    assert "introuvable" in _message_echec_connexion(exc)


def test_delai_depasse_lisible():
    message = message_delai_depasse(60)
    assert "60" in message
    assert "-1" not in message


# --- O2 : commandes regroupées ---------------------------------------------

def test_groupe_aller_retour():
    cmd = commande_groupee(["docker ps", "free -m"])
    assert parties_groupees(cmd) == ["docker ps", "free -m"]
    sortie = ("@@GS-PARTIE 0\nA\n@@GS-CODE 0\n"
              "@@GS-PARTIE 1\nB\n@@GS-CODE 3\n")
    parts = separer_groupe(CommandResult(0, sortie, "", 0.0), 2)
    assert [p.stdout.strip() for p in parts] == ["A", "B"]
    assert [p.exit_code for p in parts] == [0, 3]


def test_groupe_sortie_tronquee_ne_plante_pas():
    parts = separer_groupe(CommandResult(-1, "", "coupure", 0.0), 2)
    assert len(parts) == 2
    assert all(p.exit_code != 0 for p in parts)


def test_groupe_en_mode_fake():
    svc = FakeSshService()
    res = svc.run(commande_groupee(["uname -a", "echo bonjour"]))
    parts = separer_groupe(res, 2)
    assert "Linux" in parts[0].stdout
    assert parts[1].stdout.strip() == "ok"


# --- G1 : pare-feu inactif, anglais ou français -----------------------------

@pytest.mark.parametrize("sortie", [
    "Status: inactive", "État : inactif", "État\u00a0: inactif", "status:inactive",
])
def test_ufw_inactif_detecte(sortie):
    assert diagnostic.ufw_inactif(sortie)


@pytest.mark.parametrize("sortie", ["Status: active", "État : actif", ""])
def test_ufw_actif_pas_signale(sortie):
    assert not diagnostic.ufw_inactif(sortie)


# --- M7 : date de certificat indépendante de la langue du PC ---------------

def test_enddate_sans_locale():
    assert diagnostic.parse_enddate("notAfter=Jul 30 08:15:00 2026 GMT") == datetime(
        2026, 7, 30, 8, 15, 0)


def test_enddate_illisible():
    assert diagnostic.parse_enddate("notAfter=Juil 30 08:15:00 2026 GMT") is None


# --- Fichier absent en français (coffre) ------------------------------------

def test_coffre_cle_absente_en_francais():
    phrase, niveau = verdict_second(
        CleTunnel(), 1, "cat: /x: Aucun fichier ou dossier de ce nom")
    assert niveau == "probleme"
    assert "Lecture impossible" not in phrase


# --- M5 : SID Windows -------------------------------------------------------

def test_sid_trouve_dans_la_sortie_csv():
    sortie = '"pc\\jérôme","S-1-5-21-1111-2222-3333-1001"\r\n'
    assert _RE_SID.search(sortie).group(0) == "S-1-5-21-1111-2222-3333-1001"


# --- O5 : une seule écriture pour plusieurs clés ----------------------------

def test_set_plusieurs(tmp_path):
    path = str(tmp_path / "config.json")
    cfg = Config(path)
    cfg.set_plusieurs({"host": "10.0.0.5", "port": 2222})
    cfg2 = Config(path)
    assert cfg2.get("host") == "10.0.0.5"
    assert cfg2.get("port") == 2222


def test_set_plusieurs_cle_inconnue_ne_change_rien(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    with pytest.raises(KeyError):
        cfg.set_plusieurs({"host": "10.0.0.9", "cle_bidon": 1})
    assert cfg.get("host") != "10.0.0.9"


# --- O6 : un seul formateur de taille, un seul normaliseur ------------------

def test_taille_lisible():
    assert taille_lisible(0) == "0 o"
    assert taille_lisible(4096) == "4,0 Ko"
    assert taille_lisible(None, vide="—") == "—"
    assert taille_lisible("pas un nombre", vide="?") == "?"


def test_normaliser_comparaison():
    assert normaliser_comparaison("  Été\u00a0Photos ") == normaliser_comparaison("ete photos")


# --- M6 : codes ANSI de Docker Compose --------------------------------------

def test_filtre_ansi_compose():
    ligne = "\x1b[?25l\x1b[0G\x1b[2K[+] pull 0/1\x1b[2A"
    assert filtrer_ansi(ligne) == "[+] pull 0/1"


def test_compose_pull_progression_simple():
    cmd = build_compose_pull_cmd("compose.yaml", "/opt/stacks/x")
    assert "--progress plain" in cmd


# --- Contre-relecture du lot 4, N1 : l'erreur d'une partie groupée reste lisible ---

@pytest.mark.skipif(__import__("shutil").which("sh") is None, reason="pas de sh sur ce PC")
def test_groupe_garde_la_sortie_d_erreur_de_chaque_partie():
    import subprocess
    commandes = ["commande_absente_gs", "echo ok; echo avert >&2", "sh -c 'echo x; exit 3'"]
    cmd = commande_groupee(commandes)
    assert parties_groupees(cmd) == commandes
    sortie = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)
    parts = separer_groupe(CommandResult(sortie.returncode, sortie.stdout, sortie.stderr, 0.0), 3)
    assert parts[0].exit_code == 127 and "commande_absente_gs" in parts[0].stderr
    assert (parts[1].exit_code, parts[1].stdout, parts[1].stderr) == (0, "ok\n", "avert")
    assert (parts[2].exit_code, parts[2].stdout) == (3, "x\n")


def test_groupe_partie_en_echec_tracee_au_journal():
    from core.journal import journal
    from core.ssh import tracer_parties_en_echec
    recues = []

    def noter(genre, texte):
        recues.append((genre, texte))

    journal.entry.connect(noter)
    try:
        groupe = CommandResult(0, "", "", 0.0)
        morceaux = [CommandResult(0, "a\n", "", 0.0),
                    CommandResult(1, "", "permission denied … docker.sock", 0.0)]
        tracer_parties_en_echec(["free -m", "docker ps -a"], groupe, morceaux)
    finally:
        journal.entry.disconnect(noter)
    assert ("cmd", "$ docker ps -a") in recues
    assert any(g == "err" and "docker.sock" in t for g, t in recues)
    assert not any("free -m" in t for _g, t in recues)
