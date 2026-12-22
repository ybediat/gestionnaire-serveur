"""Tests de la brique 09 (Réglages) — diagnostic « Tester la connexion », pur.

Couvre la construction de la commande de diagnostic (quoting des chemins) et le
parsing de sa sortie structurée. Importer `ui.main_window` charge PySide6 mais
n'instancie aucun widget.
"""
from ui.main_window import build_diagnostic_cmd, parse_diagnostic


def test_build_diagnostic_cmd_contient_les_verifications():
    cmd = build_diagnostic_cmd("/opt/stacks", "/srv/backups")
    assert "uname -a" in cmd
    assert "docker --version" in cmd
    assert "test -d /opt/stacks" in cmd
    assert "test -d /srv/backups" in cmd


def test_build_diagnostic_cmd_quote_les_chemins_avec_espaces():
    cmd = build_diagnostic_cmd("/opt/mes stacks", "/srv/backups")
    assert "test -d '/opt/mes stacks'" in cmd


def test_parse_diagnostic_sortie_complete():
    sortie = (
        "UNAME|Linux srv 6.1.0 x86_64\n"
        "DOCKER|Docker version 24.0.5, build ded733b\n"
        "STACKS|1\n"
        "BACKUP|0\n"
    )
    diag = parse_diagnostic(sortie)
    assert diag["uname"] == "Linux srv 6.1.0 x86_64"
    assert diag["docker"].startswith("Docker version")
    assert diag["stacks"] is True
    assert diag["backup"] is False


def test_parse_diagnostic_vide():
    diag = parse_diagnostic("")
    assert diag["uname"] == ""
    assert diag["docker"] == ""
    assert diag["stacks"] is None
    assert diag["backup"] is None
