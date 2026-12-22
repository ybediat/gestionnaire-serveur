"""Tests de la brique 03 (Nextcloud) — logique pure, sans widgets Qt.

On teste les trois fonctions pures de `modules.nextcloud` :
  * `build_occ_cmd`    : nom de conteneur depuis la config, quoting des arguments ;
  * `parse_occ_status` : parsing tolérant du JSON (bruit avant/après) ;
  * `post_update_steps` / `planned_execution` : ordre des étapes et garantie
    « sortie de maintenance toujours tentée » même après un échec.

Importer `modules.nextcloud` charge PySide6 mais n'instancie aucun widget :
aucune QApplication n'est requise.
"""
from modules.nextcloud import (
    build_occ_cmd,
    parse_occ_status,
    planned_execution,
    post_update_steps,
)


class _FakeConfig:
    """Config minimale pour les tests (get() sur un dict fermé)."""

    def __init__(self, **values):
        self._values = values

    def get(self, key):
        return self._values[key]


# ------------------------------------------------------------- build_occ_cmd
def test_build_occ_cmd_prend_le_conteneur_de_la_config():
    cfg = _FakeConfig(nextcloud_container="nextcloud-app-1")
    cmd = build_occ_cmd(cfg, ["status", "--output=json"])
    assert cmd == (
        "docker exec -u www-data nextcloud-app-1 php occ status --output=json"
    )


def test_build_occ_cmd_accepte_un_conteneur_detecte_explicitement():
    cfg = _FakeConfig(nextcloud_container="nextcloud-par-defaut")
    cmd = build_occ_cmd(cfg, ["status"], "cloud-app-1")
    assert cmd == "docker exec -u www-data cloud-app-1 php occ status"


def test_build_occ_cmd_quote_un_argument_avec_espace():
    cfg = _FakeConfig(nextcloud_container="nextcloud")
    cmd = build_occ_cmd(cfg, ["config:system:set", "trusted_domains 1", "--value", "cloud maison"])
    assert "'trusted_domains 1'" in cmd
    assert "'cloud maison'" in cmd


def test_build_occ_cmd_neutralise_une_injection():
    cfg = _FakeConfig(nextcloud_container="nextcloud")
    cmd = build_occ_cmd(cfg, ["status; rm -rf /"])
    assert "'status; rm -rf /'" in cmd


def test_build_occ_cmd_conteneur_avec_espace_est_quote():
    cfg = _FakeConfig(nextcloud_container="mon conteneur")
    cmd = build_occ_cmd(cfg, ["status"])
    assert "'mon conteneur'" in cmd


# ----------------------------------------------------------- parse_occ_status
def test_parse_status_avec_bruit_avant_le_json():
    sortie = (
        "Nextcloud or one of the apps require upgrade\n"
        "You may use your browser or the occ upgrade command\n"
        '{"installed":true,"version":"30.0.2.2","versionstring":"30.0.2",'
        '"maintenance":false}\n'
    )
    status = parse_occ_status(sortie)
    assert status["installed"] is True
    assert status["version"] == "30.0.2"
    assert status["maintenance"] is False


def test_parse_status_maintenance_active():
    status = parse_occ_status('{"installed":true,"versionstring":"30.0.2","maintenance":true}')
    assert status["maintenance"] is True


def test_parse_status_tolere_du_bruit_apres_le_json():
    sortie = '{"versionstring":"29.0.7","maintenance":false} \nligne parasite finale'
    status = parse_occ_status(sortie)
    assert status["version"] == "29.0.7"
    assert status["maintenance"] is False


def test_parse_status_sans_json_renvoie_inconnu():
    status = parse_occ_status("erreur : conteneur introuvable")
    assert status["installed"] is None
    assert status["version"] == ""
    assert status["maintenance"] is None


def test_parse_status_json_corrompu_renvoie_inconnu():
    status = parse_occ_status("avertissement\n{ceci n'est pas du json")
    assert status["version"] == ""
    assert status["maintenance"] is None


def test_parse_status_repli_sur_version_si_pas_de_versionstring():
    status = parse_occ_status('{"version":"30.0.2.2","maintenance":false}')
    assert status["version"] == "30.0.2.2"


# -------------------------------------------- post_update_steps / planned_execution
def test_post_update_steps_dans_le_bon_ordre():
    steps = post_update_steps()
    labels = [s.label for s in steps]
    assert labels == [
        "Passage en mode maintenance",
        "Ajout des index manquants",
        "Sortie du mode maintenance",
    ]
    # La dernière étape (sortie de maintenance) est marquée « always ».
    assert steps[-1].always is True
    assert steps[0].always is False
    assert steps[1].always is False


def test_post_update_steps_arguments():
    steps = post_update_steps()
    assert steps[0].args == ["maintenance:mode", "--on"]
    assert steps[1].args == ["db:add-missing-indices"]
    assert steps[2].args == ["maintenance:mode", "--off"]


def test_planned_execution_sans_echec_execute_tout():
    steps = post_update_steps()
    executed = planned_execution(steps, fail_at=None)
    assert executed == [
        "Passage en mode maintenance",
        "Ajout des index manquants",
        "Sortie du mode maintenance",
    ]


def test_planned_execution_echec_indices_tente_toujours_maintenance_off():
    steps = post_update_steps()
    # L'ajout des index (indice 1) échoue : on saute vers la sortie de maintenance.
    executed = planned_execution(steps, fail_at=1)
    assert executed == [
        "Passage en mode maintenance",
        "Ajout des index manquants",
        "Sortie du mode maintenance",
    ]


def test_planned_execution_echec_maintenance_on_saute_les_indices_mais_pas_le_off():
    steps = post_update_steps()
    # Le passage en maintenance (indice 0) échoue : on n'ajoute PAS les index,
    # mais on tente quand même la sortie de maintenance.
    executed = planned_execution(steps, fail_at=0)
    assert executed == [
        "Passage en mode maintenance",
        "Sortie du mode maintenance",
    ]
    assert "Ajout des index manquants" not in executed
