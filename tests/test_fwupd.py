"""Tests de la brique 43 (micrologiciels, fwupd) — logique pure, sans Qt.

Couvre : parsing de l'état firmware (schéma JSON réel `get-upgrades --json` fixé
sur la sortie d'un vrai serveur : 3 bases Secure Boot UEFI KEK/db/dbx), cas
« outil absent », « aucune mise à jour », JSON illisible ; fraîcheur des
métadonnées LVFS ; résumé et niveau ; et surtout les GARDES des constructeurs :
lecture sans sudo, `--no-reboot-check` obligatoire sur l'update, aucune commande
interdite (reboot / activate / downgrade / prune / rm -r). Un dernier test
verrouille que les trois commandes tombent bien sur leur fixture en mode --fake.
"""
import os
import re
from datetime import datetime, timedelta

import pytest

from core.fwupd import (
    EtatFwupd,
    Micrologiciel,
    build_etat_cmd,
    build_refresh_cmd,
    build_update_cmd,
    metadata_age_jours,
    metadata_lisible,
    metadata_perime,
    niveau_chip,
    parse_etat,
    resume_court,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(nom: str) -> str:
    with open(os.path.join(_FIXTURES, nom), "r", encoding="utf-8") as fh:
        return fh.read()


def _etat(json_devices: str, meta: str = "1785448841", code: int = 0) -> str:
    """Fabrique une sortie composée avec le code propre à fwupdmgr."""
    return f"@@UPGRADES\n{json_devices}\n@@RESULTAT\n{code}\n@@META\n{meta}\n"


# ============================================================================
#                              PARSE_ETAT
# ============================================================================
def test_parse_etat_fixture_nominale():
    """Les 3 bases Secure Boot du vrai serveur, lues sur le schéma réel."""
    etat = parse_etat(_fixture("fwupd_etat.txt"))
    assert etat.total == 3
    assert etat.outil_absent is False
    assert etat.lecture_valide is True
    noms = [a.nom for a in etat.appareils]
    assert noms == ["KEK CA", "UEFI CA", "UEFI dbx"]
    dbx = etat.appareils[2]
    assert dbx.version_actuelle == "20230501"
    assert dbx.version_cible == "20260402"          # Releases[0] = la plus récente
    assert dbx.device_id == "362301da643102b9f38477387e2193e57abaa590"
    # Toutes les bases UEFI exigent un redémarrage (flag `needs-reboot`).
    assert all(a.redemarrage for a in etat.appareils)
    assert etat.redemarrage_requis is True
    assert etat.metadata_epoch == 1785448841


def test_parse_etat_fixture_a_jour():
    etat = parse_etat(_fixture("fwupd_etat_ajour.txt"))
    assert etat.total == 0
    assert etat.outil_absent is False
    assert etat.lecture_valide is True
    assert etat.redemarrage_requis is False


def test_parse_etat_fixture_outil_absent():
    """Serveur sans fwupd : information neutre, pas une erreur, PAS « à jour ».

    Fixture consommée ici plutôt que servie par le mode --fake (l'état factice
    nominal y est servi), pour couvrir le cas par un test.
    """
    etat = parse_etat(_fixture("fwupd_etat_absent.txt"))
    assert etat.outil_absent is True
    assert etat.total == 0
    assert resume_court(etat) == "inconnu"


def test_parse_etat_aucune_mise_a_jour():
    """fwupd présent mais rien à faire : 0 appareil, surtout PAS `outil_absent`."""
    etat = parse_etat(_etat('{"Devices": []}'))
    assert etat.total == 0
    assert etat.outil_absent is False


def test_parse_etat_upgrades_vide_ne_leve_pas():
    """`get-upgrades` peut ne rien écrire sur stdout (exit 2) : bloc vide → 0."""
    etat = parse_etat(_etat("", code=2))
    assert etat.total == 0
    assert etat.outil_absent is False
    assert etat.lecture_valide is True


def test_parse_etat_json_illisible_reste_zero():
    """Un JSON tronqué reste « aucun appareil » sans exception ni « à jour » faux."""
    etat = parse_etat(_etat('{"Devices": [ {"Name": "UEFI dbx"'))
    assert etat.total == 0
    assert etat.outil_absent is False
    assert etat.lecture_valide is False
    assert resume_court(etat) == "information indisponible"


def test_parse_etat_appareil_sans_release_ignore():
    """Un appareil sans version cible exploitable est ignoré, pas compté à tort."""
    etat = parse_etat(_etat(
        '{"Devices": [{"Name": "Bidon", "Version": "1", "Releases": []}]}'
    ))
    assert etat.total == 0


def test_parse_etat_sortie_vide_ne_leve_pas():
    etat = parse_etat("")
    assert etat.total == 0
    assert etat.outil_absent is False
    assert etat.lecture_valide is False


def test_parse_etat_echec_fwupd_ne_devient_jamais_a_jour():
    etat = parse_etat(_etat("", code=1))
    assert etat.total == 0
    assert etat.lecture_valide is False
    assert resume_court(etat) == "information indisponible"


def test_parse_etat_needs_reboot_absent():
    """Sans le flag `needs-reboot`, l'appareil n'exige pas de redémarrage."""
    etat = parse_etat(_etat(
        '{"Devices": [{"Name": "SSD", "Version": "1",'
        ' "Flags": ["updatable"], "Releases": [{"Version": "2"}]}]}'
    ))
    assert etat.total == 1
    assert etat.appareils[0].redemarrage is False
    assert etat.redemarrage_requis is False


# ============================================================================
#                        FRAÎCHEUR / RÉSUMÉ / NIVEAU
# ============================================================================
_MAINTENANT = datetime(2026, 8, 15, 12, 0, 0)


def _etat_age(jours: float) -> EtatFwupd:
    epoch = int((_MAINTENANT - timedelta(days=jours)).timestamp())
    return EtatFwupd(metadata_epoch=epoch, lecture_valide=True)


def test_metadata_age_jours():
    assert metadata_age_jours(_etat_age(5), _MAINTENANT) == pytest.approx(5.0, abs=0.01)
    assert metadata_age_jours(EtatFwupd(), _MAINTENANT) is None


def test_metadata_perime_autour_du_seuil():
    assert metadata_perime(_etat_age(29), 30, _MAINTENANT) is False
    assert metadata_perime(_etat_age(31), 30, _MAINTENANT) is True


def test_metadata_perime_quand_la_date_est_inconnue():
    assert metadata_perime(EtatFwupd(), 30, _MAINTENANT) is True


def test_metadata_lisible():
    assert metadata_lisible(EtatFwupd()) == "inconnue"
    assert "/" in metadata_lisible(_etat_age(1))


def _un(n: int) -> EtatFwupd:
    appareils = tuple(
        Micrologiciel(f"Appareil {i}", "1", "2", False) for i in range(n)
    )
    return EtatFwupd(appareils=appareils, lecture_valide=True)


def test_resume_court_trois_etats():
    assert resume_court(EtatFwupd(outil_absent=True)) == "inconnu"
    assert resume_court(_un(0)) == "à jour"
    assert resume_court(_un(1)) == "1 appareil à mettre à jour"
    assert resume_court(_un(3)) == "3 appareils à mettre à jour"


def test_niveau_chip():
    assert niveau_chip(_un(0)) == "ok"
    assert niveau_chip(_un(3)) == "warning"          # jamais `danger` (firmware)
    assert niveau_chip(EtatFwupd(outil_absent=True)) == "warning"


# ============================================================================
#                      CONSTRUCTEURS — LES GARDES
# ============================================================================
def test_lecture_sans_sudo():
    """La décision structurante : lire les firmwares ne demande aucun droit."""
    cmd = build_etat_cmd()
    assert "sudo" not in cmd
    assert "fwupdmgr get-upgrades" in cmd
    assert cmd.rstrip("'").endswith("true")          # code 0 quoi qu'il arrive


def test_refresh_cmd():
    cmd = build_refresh_cmd()
    assert cmd.startswith("sudo ")
    assert "fwupdmgr refresh" in cmd


def test_update_cmd_no_reboot_check():
    """Garantie centrale : fwupd ne redémarre jamais le serveur distant."""
    cmd = build_update_cmd()
    assert cmd.startswith("sudo ")
    assert "fwupdmgr update" in cmd
    assert "--no-reboot-check" in cmd
    assert " -y " in f" {cmd} "


def test_aucune_commande_interdite_ni_hors_perimetre():
    """CLAUDE.md interdit `rm -r`/`prune` ; la brique 43 refuse reboot / activate /
    downgrade. On inspecte les commandes RÉELLEMENT produites."""
    commandes = [build_etat_cmd(), build_refresh_cmd(), build_update_cmd()]
    interdits = [
        "rm -r", "system prune", "volume prune", "shutdown",
        "fwupdmgr activate", "--allow-older", "--allow-reinstall", "do-release-upgrade",
    ]
    for cmd in commandes:
        for interdit in interdits:
            assert interdit not in cmd, f"{interdit} dans {cmd}"
        # « reboot » n'apparaît QUE dans `--no-reboot-check`, le flag qui EMPÊCHE
        # justement fwupd de redémarrer : le retirer avant de vérifier.
        assert "reboot" not in cmd.replace("--no-reboot-check", ""), cmd


# ============================================================================
#          NON-RÉGRESSION DU MODE --fake : les 3 commandes → leur fixture
# ============================================================================
def _fixture_pour(cmd: str):
    """Reproduit la résolution de FakeSshService : première regex qui matche."""
    from core.fake_fixtures import FIXTURES

    for motif, corps, code in FIXTURES:
        if re.search(motif, cmd):
            return corps, code
    return None, 127


def test_les_commandes_tombent_sur_leur_fixture():
    from core.fake_fixtures import fixture_etat_fwupd

    corps, code = _fixture_pour(build_etat_cmd())
    assert corps is fixture_etat_fwupd and code == 0     # fonction (fake à état)

    corps, code = _fixture_pour("sudo -S -p '' " + build_refresh_cmd()[len("sudo "):])
    assert corps == "fichier:fwupd_refresh.txt" and code == 0

    corps, code = _fixture_pour("sudo -S -p '' " + build_update_cmd()[len("sudo "):])
    assert corps == "fichier:fwupd_update.txt" and code == 0


def test_fixture_fake_etat_donne_bien_trois_appareils():
    """La fixture servie en --fake se parse en 3 appareils (démo cohérente)."""
    from core.fake_fixtures import fixture_etat_fwupd, reinitialiser_etat

    reinitialiser_etat()
    etat = parse_etat(fixture_etat_fwupd())
    assert etat.total == 3
