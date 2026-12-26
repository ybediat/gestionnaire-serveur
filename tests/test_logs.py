"""Tests de la brique 02 (logs) — logique pure, sans widgets Qt.

On teste les deux fonctions pures de `modules.logs` :
  * `build_logs_command` : tail, `--timestamps`, `-f`, nom quoté ;
  * `strip_ansi` : suppression des séquences d'échappement ANSI.

Importer `modules.logs` charge PySide6 (comme `core.ssh` dans les autres tests)
mais n'instancie aucun widget : aucune QApplication n'est requise.
"""
import os
import re

import pytest

from modules.logs import (
    build_logs_command,
    build_ssh_logs_command,
    build_stack_logs_command,
    strip_ansi,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


# ----------------------------------------------------------- build_logs_command
def test_commande_de_base_contient_tail_et_suivi():
    cmd = build_logs_command("nextcloud-app-1", 1000, timestamps=False)
    assert cmd == "docker logs --tail 1000 -f nextcloud-app-1"


def test_commande_contient_le_drapeau_de_suivi():
    # ` -f` est indispensable : le FakeSshService s'en sert pour garder le flux ouvert.
    cmd = build_logs_command("web", 200, timestamps=False)
    assert " -f " in cmd


def test_horodatage_ajoute_timestamps():
    cmd = build_logs_command("web", 200, timestamps=True)
    assert "--timestamps" in cmd
    assert cmd == "docker logs --tail 200 --timestamps -f web"


def test_horodatage_absent_par_defaut():
    cmd = build_logs_command("web", 5000, timestamps=False)
    assert "--timestamps" not in cmd


def test_tail_converti_en_entier():
    # Un tail passé en chaîne est normalisé en entier dans la commande.
    cmd = build_logs_command("web", "5000", timestamps=False)  # type: ignore[arg-type]
    assert "--tail 5000" in cmd


def test_nom_avec_espace_est_quote():
    cmd = build_logs_command("mon conteneur", 200, timestamps=False)
    assert "'mon conteneur'" in cmd


def test_nom_avec_caractere_special_est_quote():
    # Un nom hostile ne doit pas pouvoir injecter une seconde commande.
    cmd = build_logs_command("web; rm -rf /", 200, timestamps=False)
    assert "'web; rm -rf /'" in cmd


def test_commande_docker_periode_sans_suivi():
    cmd = build_logs_command("web", 200, False, since="1h", follow=False)
    assert cmd == "docker logs --tail 200 --since 1h web"


def test_tail_negatif_est_refuse():
    with pytest.raises(ValueError):
        build_logs_command("web", -1, False)


# --------------------------------------------------------- journaux du SSH
def test_commande_ssh_couvre_les_deux_noms_d_unite():
    cmd = build_ssh_logs_command(1000)
    assert "--unit=ssh.service" in cmd
    assert "--unit=sshd.service" in cmd
    assert "--lines 1000" in cmd
    assert cmd.endswith(" -f")


def test_commande_ssh_convertit_la_periode_et_mode_historique():
    cmd = build_ssh_logs_command(200, since="1h", follow=False)
    assert "--since '1 hour ago'" in cmd
    assert " -f" not in cmd


# ----------------------------------------------------- journaux d'une stack
def test_commande_stack_reutilise_le_contexte_compose():
    cmd = build_stack_logs_command(
        "next cloud", ["/opt/stacks/cloud/compose.yaml"],
        "/opt/stacks/cloud", 1000, True, since="1h", follow=True,
    )
    assert "--project-name 'next cloud'" in cmd
    assert "--project-directory /opt/stacks/cloud" in cmd
    assert "-f /opt/stacks/cloud/compose.yaml" in cmd
    assert "logs --no-color --tail 1000 --timestamps --since 1h --follow" in cmd


def test_commande_stack_historique_ne_suit_pas():
    cmd = build_stack_logs_command("demo", [], "", 200, False, follow=False)
    assert cmd == "docker compose --project-name demo logs --no-color --tail 200"


def test_commande_stack_resout_un_compose_relatif_dans_son_dossier():
    cmd = build_stack_logs_command(
        "demo", ["compose.yaml"], "/opt/stacks/demo", 200, False
    )
    assert "-f /opt/stacks/demo/compose.yaml" in cmd


# --------------------------------------------------------------------- strip_ansi
def test_strip_ansi_retire_les_couleurs():
    colore = "\x1b[33mPHP Warning:\x1b[0m filesize() a \x1b[1méchoué\x1b[0m"
    assert strip_ansi(colore) == "PHP Warning: filesize() a échoué"


def test_strip_ansi_laisse_le_texte_normal_intact():
    ligne = '10.0.0.14 - - "GET /status.php HTTP/1.1" 200 786'
    assert strip_ansi(ligne) == ligne


def test_strip_ansi_retire_osc_et_controles():
    texte = "\x1b]8;;https://example.invalid\x07lien\x1b]8;;\x07\x00"
    assert strip_ansi(texte) == "lien"


def test_strip_ansi_sur_la_ligne_reelle_de_la_fixture():
    with open(os.path.join(_FIXTURES, "docker_logs.txt"), "r", encoding="utf-8") as fh:
        lignes = fh.read().splitlines()
    ligne_ansi = next(l for l in lignes if "\x1b" in l)
    nettoyee = strip_ansi(ligne_ansi)
    assert "\x1b" not in nettoyee
    assert "PHP Warning:" in nettoyee
    assert "filesize()" in nettoyee


# ------------------------------------------------------------ horodater_ligne
# L'heure attendue est calculée avec la même conversion vers le fuseau de ce
# PC : les tests ne dépendent pas du fuseau de la machine qui les lance.
from datetime import datetime, timedelta, timezone  # noqa: E402

from modules.logs import horodater_ligne  # noqa: E402


def _local(annee, mois, jour, h, mi, s, decalage_h=0):
    instant = datetime(annee, mois, jour, h, mi, s,
                       tzinfo=timezone(timedelta(hours=decalage_h)))
    return instant.astimezone().strftime("%d/%m/%Y %H:%M:%S")


def test_horodatage_docker_utc_nanosecondes():
    ligne = "2026-12-06T00:11:59.123456789Z Serveur prêt"
    attendu = f"{_local(2026, 12, 6, 0, 11, 59)} Serveur prêt"
    assert horodater_ligne(ligne) == attendu


def test_horodatage_journalctl_short_iso():
    ligne = "2026-09-12T09:41:12+0200 serveur sshd[1842]: Accepted publickey"
    attendu = f"{_local(2026, 9, 12, 9, 41, 12, 2)} serveur sshd[1842]: Accepted publickey"
    assert horodater_ligne(ligne) == attendu


def test_horodatage_apres_le_prefixe_compose():
    ligne = "db-1   | 2026-09-12T10:14:02+02:00 LOG: connexion autorisée"
    attendu = f"db-1   | {_local(2026, 9, 12, 10, 14, 2, 2)} LOG: connexion autorisée"
    assert horodater_ligne(ligne) == attendu


def test_ligne_sans_horodatage_inchangee():
    ligne = '10.0.0.14 - - [18/Jul/2026:08:03:11 +0200] "GET / HTTP/1.1" 200'
    assert horodater_ligne(ligne) == ligne


def test_horodatage_sans_fuseau_garde_l_heure_telle_quelle():
    assert horodater_ligne("2026-01-02T03:04:05 message") == "02/01/2026 03:04:05 message"


def test_fixture_horodatee_toutes_les_lignes_converties():
    # Chaque ligne de la réponse factice à `docker logs --timestamps` commence
    # par une date JJ/MM/AAAA HH:MM:SS une fois réécrite.
    with open(os.path.join(_FIXTURES, "docker_logs_horodates.txt"),
              "r", encoding="utf-8") as fh:
        lignes = [l for l in fh.read().splitlines() if l]
    assert len(lignes) == 50
    for ligne in lignes:
        assert re.match(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2} ",
                        horodater_ligne(strip_ansi(ligne)))
