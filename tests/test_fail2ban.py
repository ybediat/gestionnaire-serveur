"""Tests fail2ban (page Santé) — logique pure, sans Qt.

Couvre : parsing de l'état (absent / jails / bans horodatés), tri par récence et
troncature, validation des IP, liste verte (lecture, boucle locale toujours
réinjectée) et garde-fous de la commande d'écriture.
"""
from datetime import datetime

from core.fail2ban import (
    ALWAYS_IGNORED,
    IGNORE_FILE,
    F2bBan,
    build_ignore_list_cmd,
    build_status_cmd,
    build_unban_cmd,
    build_write_ignore_cmd,
    is_always_ignored,
    normalize_ip,
    parse_ignore_list,
    parse_status,
    recent_bans,
    sanitize_ignore_list,
)

_SORTIE = (
    "JAIL|sshd|2|17\n"
    "BAN|sshd|1.2.3.4 \t2026-07-18 10:23:45 + 600 = 2026-07-18 10:33:45\n"
    "BAN|sshd|5.6.7.8 \t2026-07-18 11:00:00 + 600 = 2026-07-18 11:10:00\n"
    "JAIL|nginx-http-auth|1|3\n"
    "BAN|nginx-http-auth|9.9.9.9 \t2026-07-17 08:00:00 + 600 = 2026-07-17 08:10:00\n"
)


# ------------------------------------------------------------------- état
def test_parse_status_jails_et_bans():
    installed, jails, bans = parse_status(_SORTIE)
    assert installed is True
    assert [j.name for j in jails] == ["sshd", "nginx-http-auth"]
    assert jails[0].currently_banned == 2
    assert jails[0].total_banned == 17
    assert len(bans) == 3
    assert bans[0].ip == "1.2.3.4"
    assert bans[0].jail == "sshd"
    assert bans[0].since == datetime(2026, 7, 18, 10, 23, 45)
    assert bans[0].until == datetime(2026, 7, 18, 10, 33, 45)


def test_parse_status_fail2ban_absent():
    installed, jails, bans = parse_status("F2B|absent\n")
    assert installed is False
    assert jails == [] and bans == []


def test_parse_status_vide_et_lignes_parasites():
    installed, jails, bans = parse_status("")
    assert (installed, jails, bans) == (True, [], [])
    # Une ligne inattendue ne doit pas lever.
    installed, jails, bans = parse_status("bruit\nJAIL|\nBAN|sshd\n")
    assert jails == [] and bans == []


def test_parse_status_ban_sans_horodatage():
    _, _, bans = parse_status("BAN|sshd|4.4.4.4\n")
    assert bans[0].ip == "4.4.4.4"
    assert bans[0].since is None


# ------------------------------------------------------------- récence
def test_recent_bans_trie_du_plus_recent_et_tronque():
    _, _, bans = parse_status(_SORTIE)
    recents = recent_bans(bans, 2)
    assert [b.ip for b in recents] == ["5.6.7.8", "1.2.3.4"]


def test_recent_bans_non_horodates_en_dernier():
    bans = [
        F2bBan("1.1.1.1", "sshd", None, None),
        F2bBan("2.2.2.2", "sshd", datetime(2026, 7, 18, 9, 0, 0), None),
    ]
    assert [b.ip for b in recent_bans(bans, 5)] == ["2.2.2.2", "1.1.1.1"]


def test_recent_bans_limite_zero():
    _, _, bans = parse_status(_SORTIE)
    assert recent_bans(bans, 0) == []


# ---------------------------------------------------------- validation IP
def test_normalize_ip_valides():
    assert normalize_ip("192.168.1.10") == "192.168.1.10"
    assert normalize_ip("  8.8.8.8 ") == "8.8.8.8"
    assert normalize_ip("::1") == "::1"
    assert normalize_ip("192.168.1.0/24") == "192.168.1.0/24"
    # Hôte dans un réseau : normalisé sans lever (strict=False).
    assert normalize_ip("192.168.1.5/24") == "192.168.1.0/24"


def test_normalize_ip_invalides():
    for mauvais in ["", "   ", "pas une ip", "999.1.1.1", "1.2.3.4; rm -rf /"]:
        assert normalize_ip(mauvais) is None


# ------------------------------------------------------------ liste verte
def test_parse_ignore_list():
    sortie = "IGNORE|127.0.0.1/8\nIGNORE|192.168.1.50\nSOURCE|fichier\n"
    ips, source = parse_ignore_list(sortie)
    assert ips == ["127.0.0.1/8", "192.168.1.50"]
    assert source == "fichier"


def test_parse_ignore_list_vide():
    assert parse_ignore_list("") == ([], "")


def test_sanitize_reinjecte_toujours_la_boucle_locale():
    resultat = sanitize_ignore_list([])
    assert "127.0.0.0/8" in resultat and "::1" in resultat


def test_sanitize_ecarte_les_entrees_invalides_et_dedoublonne():
    resultat = sanitize_ignore_list(["8.8.8.8", "n'importe quoi", "8.8.8.8"])
    assert resultat.count("8.8.8.8") == 1
    assert "n'importe quoi" not in resultat


def test_is_always_ignored():
    assert is_always_ignored("127.0.0.1/8") is True
    assert is_always_ignored("::1") is True
    assert is_always_ignored("8.8.8.8") is False


# -------------------------------------------------------------- commandes
def test_build_write_ignore_cmd_garde_fous():
    cmd = build_write_ignore_cmd(["203.0.113.7"])
    # Écrire dans /etc/fail2ban demande root : `sudo` de TÊTE (le seul que
    # `preparer_sudo` réécrit), script entier sous un unique `sudo sh -c`.
    assert cmd.startswith("sudo sh -c ")
    assert IGNORE_FILE in cmd
    assert "203.0.113.7" in cmd
    assert "127.0.0.0/8" in cmd            # boucle locale réinjectée
    assert "cp -a" in cmd                  # sauvegarde
    assert 'mv "$F.tmp" "$F"' in cmd       # écriture atomique
    assert "fail2ban-client -t" in cmd     # validation de la conf
    assert "fail2ban-client reload" in cmd


def test_build_write_ignore_cmd_ignore_les_entrees_invalides():
    cmd = build_write_ignore_cmd(["1.2.3.4; rm -rf /"])
    assert "rm -rf /" not in cmd


def test_build_unban_cmd():
    """`sudo` en tête (régression du 26/07/2026 : parler au socket fail2ban
    demande root, et le compte SSH ne l'est pas forcément)."""
    assert build_unban_cmd("1.2.3.4") == "sudo fail2ban-client unban 1.2.3.4"


def test_build_status_et_ignore_list_cmds():
    status = build_status_cmd()
    assert "fail2ban-client status" in status
    assert "banip --with-time" in status
    assert "F2B|absent" in status          # dégradation si non installé
    assert IGNORE_FILE in build_ignore_list_cmd()


def test_les_lectures_fail2ban_demandent_root():
    """Elles interrogent le socket de fail2ban, réservé à root. Sans `sudo`,
    un compte ordinaire lit du vide : « aucune jail, aucune IP bannie » — un
    état FAUX, indistinguable d'un serveur sain. Et pour la liste verte, le
    premier ajout effacerait les `ignoreip` existants."""
    for cmd in (build_status_cmd(), build_ignore_list_cmd()):
        assert cmd.startswith("sudo sh -c ")
        # Un seul `sudo`, en tête : `preparer_sudo` ne réécrit que celui-là.
        assert cmd.count("sudo ") == 1
