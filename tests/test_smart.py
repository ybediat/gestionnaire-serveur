"""Tests de l'état physique des disques (S.M.A.R.T., `core/smart.py`) — sans Qt.

Couvre : le parsing de la sortie composée (quatre disques de la fixture --fake,
outil absent, machine virtuelle, NVMe, JSON malformé, sortie vide), les niveaux
par disque et leurs bornes, le niveau global, les gardes de la commande
(lecture seule, sudo, pas de here-document), la règle d'audit `disques_sains`
et la résolution de la commande sur sa fixture en mode --fake.
"""
import re
import shlex
from dataclasses import replace

import pytest

import regles_audit as ra
from core import diagnostic, smart
from tests.conftest import lire_fixture


def _etat(nom_fixture: str) -> smart.EtatSmart:
    return smart.parse_etat(lire_fixture(nom_fixture))


def _par_nom(etat: smart.EtatSmart) -> dict[str, smart.DisqueSmart]:
    return {d.nom: d for d in etat.disques}


# Disque sain de référence pour les tests de bornes.
SAIN = smart.DisqueSmart(nom="sda", modele="X", lisible=True, sante_ok=True,
                         temperature_c=35, heures=1000, secteurs_realloues=0)


# ============================================================================
#                                  PARSING
# ============================================================================
def test_fixture_fake_quatre_disques():
    etat = _etat("smart_etat.txt")
    assert not etat.outil_absent and not etat.virtualise
    disques = _par_nom(etat)
    assert list(disques) == ["sda", "sdb", "sdc", "sdd"]

    assert smart.niveau_disque(disques["sda"]) == "ok"
    assert disques["sda"].modele == "Samsung SSD 860 EVO 500GB"
    assert disques["sda"].temperature_c == 34

    sdb = disques["sdb"]
    assert smart.niveau_disque(sdb) == "warning"
    assert sdb.secteurs_realloues == 8
    assert "zones abîmées (8)" in smart.verdict_disque(sdb)
    assert sdb.transport == "usb"

    sdc = disques["sdc"]
    assert not sdc.lisible and sdc.sante_ok is None
    assert smart.niveau_disque(sdc) == smart.NIVEAU_INCONNU
    assert "boîtier USB" in smart.verdict_disque(sdc)

    # sdd : comme le Toshiba réel, ni 187, ni 197, ni 198 → None, jamais 0.
    sdd = disques["sdd"]
    assert smart.niveau_disque(sdd) == "ok"
    assert sdd.erreurs_signalees is None
    assert sdd.secteurs_en_attente is None and sdd.secteurs_illisibles is None
    # La température vient de `temperature.current`, jamais de l'attribut 194.
    assert sdd.temperature_c == 41

    assert smart.niveau_global(etat) == "warning"
    assert smart.resume_court(etat) == "1 disque à surveiller"


def test_outil_absent():
    etat = _etat("smart_etat_absent.txt")
    assert etat.outil_absent and not etat.disques
    assert smart.resume_court(etat) == "smartmontools non installé"
    assert smart.niveau_global(etat) == smart.NIVEAU_INCONNU


def test_machine_virtuelle():
    etat = _etat("smart_etat_vm.txt")
    assert etat.virtualise and not etat.lisibles
    assert smart.resume_court(etat) == "non lisible (machine virtuelle)"
    assert smart.niveau_global(etat) == smart.NIVEAU_INCONNU


def test_nvme_usure_et_alerte_critique():
    disques = _par_nom(_etat("smart_etat_nvme.txt"))
    usé = disques["nvme0n1"]
    assert usé.nvme and usé.usure_pct == 84 and usé.erreurs_signalees == 0
    assert smart.niveau_disque(usé) == "warning"
    assert "84 %" in smart.verdict_disque(usé)

    critique = disques["nvme1n1"]
    assert critique.alerte_critique_nvme and critique.erreurs_signalees == 3
    assert smart.niveau_disque(critique) == "danger"


def test_json_malforme_sans_exception():
    etat = smart.parse_etat("@@VIRT\nnone\n@@DISQUE sda sata\n{ pas du json\n")
    (disque,) = etat.disques
    assert not disque.lisible
    assert smart.niveau_disque(disque) == smart.NIVEAU_INCONNU


def test_sortie_vide_aucun_disque_jamais_sain():
    for sortie in ("", None, "n'importe quoi"):
        etat = smart.parse_etat(sortie)
        assert etat.disques == () and not etat.outil_absent
        assert smart.niveau_global(etat) == smart.NIVEAU_INCONNU
        assert "sain" not in smart.resume_court(etat)


def test_lecture_sans_sudo_permission_refusee():
    """Capture réelle sans sudo : JSON valide, pas de `smart_status`."""
    sortie = (
        "@@VIRT\nnone\n@@DISQUE sda sata\n"
        '{"smartctl": {"messages": [{"string": "Smartctl open device: /dev/sda '
        'failed: Permission denied", "severity": "error"}], "exit_status": 2}}\n'
    )
    (disque,) = smart.parse_etat(sortie).disques
    assert not disque.lisible and disque.raison == smart.RAISON_DROITS
    assert "droits root" in smart.verdict_disque(disque)


def test_usb_sans_sudo_accuse_les_droits_pas_le_boitier():
    """Sans sudo, un disque USB échoue aussi par « Permission denied » :
    la raison affichée doit être les droits, pas le boîtier."""
    sortie = (
        "@@VIRT\nnone\n@@DISQUE sdb usb\n"
        '{"smartctl": {"messages": [{"string": "Smartctl open device: /dev/sdb '
        'failed: Permission denied", "severity": "error"}], "exit_status": 2}}\n'
    )
    (disque,) = smart.parse_etat(sortie).disques
    assert disque.raison == smart.RAISON_DROITS


def test_disque_en_veille():
    sortie = (
        "@@VIRT\nnone\n@@DISQUE sdb usb\n"
        '{"smartctl": {"messages": [{"string": "Device is in STANDBY mode, '
        'exit(2)", "severity": "information"}], "exit_status": 2}}\n'
    )
    (disque,) = smart.parse_etat(sortie).disques
    assert disque.en_veille and not disque.lisible
    assert smart.niveau_disque(disque) == smart.NIVEAU_INCONNU
    assert "veille" in smart.verdict_disque(disque).lower()


def test_disque_eveille_n_est_pas_en_veille():
    """`ACTIVE or IDLE` (capture réelle d'un disque éveillé) ne vaut pas veille."""
    disques = _par_nom(_etat("smart_etat.txt"))
    assert not any(d.en_veille for d in disques.values())


def test_lecture_normalisee_casse_et_espaces():
    """Valeur de virtualisation et transport lus normalisés."""
    sortie = "@@VIRT\n  NONE \n@@DISQUE sdb USB\n{}\n"
    etat = smart.parse_etat(sortie)
    assert not etat.virtualise
    assert etat.disques[0].transport == "usb"


# ============================================================================
#                                  NIVEAUX
# ============================================================================
def test_niveau_ok_et_danger():
    assert smart.niveau_disque(SAIN) == "ok"
    assert smart.niveau_disque(replace(SAIN, sante_ok=False)) == "danger"
    assert smart.niveau_disque(replace(SAIN, alerte_critique_nvme=True)) == "danger"
    # Un disque qui annonce sa panne l'emporte sur tout le reste.
    assert smart.niveau_disque(replace(SAIN, sante_ok=False,
                                       secteurs_realloues=3)) == "danger"


@pytest.mark.parametrize("champ", ["secteurs_realloues", "secteurs_en_attente",
                                   "secteurs_illisibles", "erreurs_signalees"])
def test_un_compteur_positif_donne_warning(champ):
    assert smart.niveau_disque(replace(SAIN, **{champ: 1})) == "warning"


def test_bornes_usure():
    nvme = replace(SAIN, nvme=True)
    assert smart.niveau_disque(replace(nvme, usure_pct=79)) == "ok"
    assert smart.niveau_disque(replace(nvme, usure_pct=80)) == "warning"


def test_bornes_temperature():
    assert smart.niveau_disque(replace(SAIN, temperature_c=54)) == "ok"
    assert smart.niveau_disque(replace(SAIN, temperature_c=55)) == "warning"
    nvme = replace(SAIN, nvme=True)
    assert smart.niveau_disque(replace(nvme, temperature_c=69)) == "ok"
    assert smart.niveau_disque(replace(nvme, temperature_c=70)) == "warning"
    assert "70 °C" in smart.verdict_disque(replace(nvme, temperature_c=70))


def test_sante_inconnue_jamais_ok():
    assert smart.niveau_disque(replace(SAIN, sante_ok=None)) != "ok"
    assert smart.niveau_disque(replace(SAIN, lisible=False)) == smart.NIVEAU_INCONNU


def test_niveau_global_inconnu_n_aggrave_pas_danger_l_emporte():
    illisible = smart.DisqueSmart(nom="sdc")
    etat = smart.EtatSmart(disques=(SAIN, illisible))
    assert smart.niveau_global(etat) == "ok"
    etat = smart.EtatSmart(disques=(SAIN, replace(SAIN, nom="sdb", secteurs_realloues=2),
                                    replace(SAIN, nom="sdd", sante_ok=False), illisible))
    assert smart.niveau_global(etat) == "danger"
    assert smart.resume_court(etat) == "1 disque en panne annoncée"


def test_resume_disques_sains():
    etat = smart.EtatSmart(disques=(SAIN, replace(SAIN, nom="sdb"),
                                    replace(SAIN, nom="sdc")))
    assert smart.resume_court(etat) == "3 disques sains"


@pytest.mark.parametrize("heures,attendu", [
    (None, ""),
    (100, "moins d'un mois de fonctionnement"),
    (730 * 5, "5 mois de fonctionnement"),
    (8760, "1 an de fonctionnement"),
    (8760 * 3 + 730 * 2, "3 ans et 2 mois de fonctionnement"),
])
def test_age_lisible(heures, attendu):
    assert smart.age_lisible(heures) == attendu


def test_titres_evenements_rediges():
    assert smart.titre_evenement("sdb", "warning") == \
        "Le disque sdb commence à montrer des signes d'usure"
    assert smart.titre_evenement("sdb", "danger") == "Le disque sdb annonce une panne"


# ============================================================================
#                               COMMANDE
# ============================================================================
def test_commande_lecture_seule_et_sudo():
    cmd = smart.build_etat_cmd()
    assert cmd.startswith("sudo sh -c ")
    script = shlex.split(cmd)[3]
    assert "-n standby" in script and "smartctl -j" in script
    assert not re.search(r"(^|\s)-t(\s|$)", script)        # aucun autotest
    assert "-s on" not in script and not re.search(r"\s-o\s", script)
    assert not re.search(r"\brm\b", script)
    assert "<<" not in script                              # pas de here-document
    # Le code retour de smartctl est un masque de bits : jamais bloquant.
    assert "|| true" in script and script.rstrip().endswith("true")


def test_commande_tombe_sur_sa_fixture_en_fake():
    from core.fake_fixtures import FIXTURES

    cmd = smart.build_etat_cmd()
    for forme in (cmd, "sudo -S -p '' " + cmd[len("sudo "):], cmd[len("sudo "):]):
        for motif, corps, code in FIXTURES:
            if re.search(motif, forme):
                assert corps == "fichier:smart_etat.txt" and code == 0
                break
        else:
            pytest.fail(f"aucune fixture pour {forme[:40]}")


# ============================================================================
#                           RÈGLE D'AUDIT disques_sains
# ============================================================================
class _Config(dict):
    pass


def _juger(fixture: str = "", texte: str = "", code: int = 0, config=None):
    regle = ra.regle("disques_sains")
    assert regle is not None and regle.domaine == ra.DOMAINE_DISQUE
    contenu = lire_fixture(fixture) if fixture else texte
    sortie = ra.Sortie(commande=smart.build_etat_cmd(), stdout=contenu, code=code)
    return regle.evaluer([sortie], ra.contexte(config))


def test_audit_a_ameliorer_sur_la_fixture_fake():
    assert _juger("smart_etat.txt").verdict == diagnostic.A_AMELIORER


def test_audit_conforme_et_probleme():
    sain = lire_fixture("smart_etat.txt").replace('"value": 8, "string": "8"',
                                                  '"value": 0, "string": "0"')
    assert _juger(texte=sain).verdict == diagnostic.CONFORME
    assert _juger("smart_etat_nvme.txt").verdict == diagnostic.PROBLEME


@pytest.mark.parametrize("fixture", ["smart_etat_absent.txt", "smart_etat_vm.txt"])
def test_audit_non_applicable(fixture):
    assert _juger(fixture).verdict == diagnostic.NON_APPLICABLE


def test_audit_non_applicable_sans_disque_lisible_ou_cle_desactivee():
    assert _juger(texte="@@VIRT\nnone\n").verdict == diagnostic.NON_APPLICABLE
    config = _Config(smart_check_enabled=False)
    assert ra.regle("disques_sains").construire(ra.contexte(config)) == []
    assert _juger("smart_etat.txt", config=config).verdict == diagnostic.NON_APPLICABLE


def test_audit_commande_partagee_avec_sante():
    assert ra.regle("disques_sains").construire({}) == [smart.build_etat_cmd()]


# ============================================================================
#                 « SA VIE » ET AUTOTESTS (affichés, jamais jugés)
# ============================================================================
def test_commande_lit_le_journal_des_autotests_sans_en_lancer():
    script = shlex.split(smart.build_etat_cmd())[3]
    assert "-l selftest" in script
    assert not re.search(r"(^|\s)-t(\s|$)", script)


def test_vie_et_autotest_ata():
    sda = _par_nom(_etat("smart_etat.txt"))["sda"]
    assert sda.allumages == 112
    assert sda.octets_ecrits is None and sda.reserve_pct is None   # pas un NVMe
    (test,) = sda.autotests
    assert test.genre == "court" and test.resultat == smart.AUTOTEST_REUSSI
    ligne = smart.ligne_autotest(test, sda.heures)
    assert ligne.startswith("Test court : terminé sans erreur")
    assert "14 jours de fonctionnement" in ligne                  # 340 h d'écart
    libelles = [l for l, _, _ in smart.details_vie(sda)]
    assert libelles == ["allumages"]


def test_vie_et_autotests_nvme():
    disque = _par_nom(_etat("smart_etat_nvme.txt"))["nvme0n1"]
    assert disque.allumages == 340
    assert disque.octets_ecrits == 98_000_000 * smart.OCTETS_PAR_UNITE_NVME
    assert disque.reserve_pct == 100 and disque.reserve_seuil_pct == 10
    genres = [(t.genre, t.resultat) for t in disque.autotests]
    assert genres == [("long", smart.AUTOTEST_INTERROMPU),
                      ("court", smart.AUTOTEST_REUSSI)]
    vie = dict((l, v) for l, v, _ in smart.details_vie(disque))
    assert vie["données écrites"] == "50,2 To"
    assert vie["réserve de secours"] == "100 %"


def test_vie_ne_change_pas_le_verdict():
    """Une réserve basse ou un autotest raté sont AFFICHÉS, pas jugés ici."""
    disque = replace(SAIN, reserve_pct=5, reserve_seuil_pct=10,
                     autotests=(smart.Autotest("court", smart.AUTOTEST_ECHEC, 900),))
    assert smart.niveau_disque(disque) == smart.niveau_disque(SAIN)


def test_etat_autotest_ata_par_code():
    assert smart._etat_autotest_ata({"value": 0x79}) == smart.AUTOTEST_ECHEC       # lecture
    assert smart._etat_autotest_ata({"value": 0x10}) == smart.AUTOTEST_INTERROMPU
    assert smart._etat_autotest_ata({"value": 0xF3}) == smart.AUTOTEST_EN_COURS
    assert smart._etat_autotest_ata({}) == smart.AUTOTEST_INCONNU


def test_journal_autotests_malforme_ne_casse_rien():
    sortie = ('@@VIRT\nnone\n@@DISQUE sda sata\n'
              '{"smart_status": {"passed": true}, '
              '"ata_smart_self_test_log": {"standard": {"table": [42, null]}}}\n')
    (disque,) = smart.parse_etat(sortie).disques
    assert all(t.resultat == smart.AUTOTEST_INCONNU for t in disque.autotests)


def test_disque_illisible_sans_vie_ni_autotest():
    sdc = _par_nom(_etat("smart_etat.txt"))["sdc"]
    assert sdc.autotests == () and smart.details_vie(sdc) == []


def test_chaque_ligne_du_detail_a_son_infobulle():
    disque = _par_nom(_etat("smart_etat_nvme.txt"))["nvme0n1"]
    for libelle, _, _ in [*smart.compteurs_expliques(disque), *smart.details_vie(disque)]:
        assert smart.INFOBULLES.get(libelle), libelle
    assert smart.INFOBULLES["autotests"]


def test_taille_lisible():
    assert smart.taille_lisible(None) == ""
    assert smart.taille_lisible(999) == "999 o"
    assert smart.taille_lisible(1_500_000_000) == "1,5 Go"
