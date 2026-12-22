"""Tests de la brique 06 (Santé serveur) — logique pure, sans widgets Qt.

Couvre : les quatre parseurs à contrat sur les fixtures (valeurs exactes),
le niveau des disques (88 % → warning) et de la RAM, la détection du cache de
build récupérable, et le comportement sur sorties vides (listes vides, (0, 0),
sans jamais lever).

Importer `modules.sante` charge PySide6 mais n'instancie aucun widget.
"""
import os

import pytest
from PySide6.QtGui import QCloseEvent

from modules.sante import (
    DockerCleanupItem,
    DialogClesDropbear,
    build_du_cmd,
    build_image_dangling_cmd,
    build_ps_exited_cmd,
    build_remove_containers_cmd,
    build_remove_images_cmd,
    disk_level,
    franchissement,
    parse_cleanup_items,
    parse_df,
    parse_docker_df,
    parse_du_size,
    parse_free,
    parse_lines,
    parse_uptime,
    ram_level,
    reclaimable_is_empty,
    worst_level,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(name: str) -> str:
    with open(os.path.join(_FIXTURES, name), "r", encoding="utf-8") as fh:
        return fh.read()


# ------------------------------------------------------------------ parse_free
def test_parse_free_ligne_mem():
    used, total = parse_free(_fixture("free.txt"))
    assert (used, total) == (3120, 7976)


def test_parse_free_vide_ne_leve_pas():
    assert parse_free("") == (0, 0)
    assert parse_free("bruit sans ligne Mem") == (0, 0)


# -------------------------------------------------------------------- parse_df
def test_parse_df_trois_montages_et_pourcentages():
    disks = parse_df(_fixture("df.txt"))
    assert [d.target for d in disks] == ["/", "/boot", "/srv"]
    assert [d.pct for d in disks] == [50, 13, 88]
    srv = disks[-1]
    assert (srv.size, srv.used, srv.avail) == ("916G", "798G", "118G")


def test_parse_df_disque_88_est_warning():
    disks = parse_df(_fixture("df.txt"))
    srv = next(d for d in disks if d.target == "/srv")
    assert disk_level(srv.pct) == "warning"


def test_parse_df_montage_avec_espace():
    # Le parsing depuis la droite doit préserver un montage contenant un espace.
    line = "/mnt/mon disque   100G   90G   10G   90%"
    disks = parse_df(line)
    assert disks[0].target == "/mnt/mon disque"
    assert disks[0].pct == 90


def test_parse_df_vide_ne_leve_pas():
    assert parse_df("") == []
    assert parse_df("Mounted on    Size  Used Avail Use%\n") == []


# ------------------------------------------------------------- parse_docker_df
def test_parse_docker_df_quatre_lignes():
    lines = parse_docker_df(_fixture("docker_system_df.txt"))
    assert [l.type for l in lines] == [
        "Images",
        "Containers",
        "Local Volumes",
        "Build Cache",
    ]
    build = lines[-1]
    assert build.total == "38"
    assert build.size == "1.567GB"
    assert build.reclaimable == "1.567GB (100%)"


def test_parse_docker_df_vide_ne_leve_pas():
    assert parse_docker_df("") == []
    assert parse_docker_df("TYPE   TOTAL   ACTIVE   SIZE   RECLAIMABLE\n") == []


# ---------------------------------------------------------------- parse_uptime
def test_parse_uptime_compacte_les_espaces():
    assert parse_uptime(_fixture("uptime.txt")) == (
        "14:32:01 up 5 days, 3:12, 2 users, load average: 0.15, 0.10, 0.09"
    )


def test_parse_uptime_vide():
    assert parse_uptime("") == ""


# ------------------------------------------------------------- niveaux & divers
def test_ram_level_seuils():
    assert ram_level(0) == "ok"
    assert ram_level(69.9) == "ok"
    assert ram_level(70) == "warning"
    assert ram_level(89.9) == "warning"
    assert ram_level(90) == "danger"
    assert ram_level(100) == "danger"


def test_disk_level_seuils():
    assert disk_level(85) == "ok"
    assert disk_level(86) == "warning"
    assert disk_level(88) == "warning"
    assert disk_level(94) == "warning"
    assert disk_level(95) == "danger"
    assert disk_level(100) == "danger"


def test_parse_du_size():
    assert parse_du_size(_fixture("du_backups.txt")) == "4.2G"
    assert parse_du_size("") == "—"


def test_parse_lines_conteneurs_et_images():
    assert parse_lines("première\n\n deuxième \n") == ["première", "deuxième"]
    assert parse_lines("") == []


def test_parse_cleanup_items_garde_identifiant_et_libelle():
    conteneurs = parse_cleanup_items(_fixture("ps_exited.txt"))
    assert conteneurs == [
        DockerCleanupItem("a1b2c3d4e5f6", "old-nginx (nginx:1.21)")
    ]
    images = parse_cleanup_items(_fixture("image_dangling.txt"))
    assert [item.identifier for item in images] == [
        "3a1b2c3d4e5f", "9f8e7d6c5b4a",
    ]


def test_parse_cleanup_items_refuse_toute_sortie_non_identifiee():
    assert parse_cleanup_items("old-nginx (nginx:1.21)\n") == []
    assert parse_cleanup_items("$(commande)|piège\n") == []
    assert parse_cleanup_items("") == []


def test_suppressions_docker_visent_exactement_les_ids_confirmes():
    items = [
        DockerCleanupItem("a1b2c3d4e5f6", "un"),
        DockerCleanupItem("0123456789ab", "deux"),
    ]
    assert build_remove_containers_cmd(items) == (
        "docker container rm a1b2c3d4e5f6 0123456789ab"
    )
    assert build_remove_images_cmd(items) == (
        "docker image rm a1b2c3d4e5f6 0123456789ab"
    )
    assert "prune" not in build_remove_containers_cmd(items)
    assert "prune" not in build_remove_images_cmd(items)


def test_suppression_docker_refuse_liste_vide_ou_id_douteux():
    with pytest.raises(ValueError):
        build_remove_containers_cmd([])
    with pytest.raises(ValueError):
        build_remove_images_cmd([DockerCleanupItem("$(id)", "piège")])


def test_commandes_inventaire_docker_emettent_ids_et_libelles():
    assert "{{.ID}}|{{.Names}}" in build_ps_exited_cmd()
    assert "--no-trunc" in build_ps_exited_cmd()
    assert "{{.ID}}|{{.ID}}" in build_image_dangling_cmd()


def test_dialogue_dropbear_refuse_fermeture_pendant_ecriture(qapp):
    class ConfigFactice:
        def get(self, _key):
            return ""

    class SshFactice:
        est_root = True

        def run_async(self, _cmd, callback, **_kwargs):
            callback(type("Resultat", (), {"exit_code": 0, "stdout": ""})())

    dialogue = DialogClesDropbear(None, SshFactice(), ConfigFactice())
    dialogue._occupe = True
    dialogue._maj_boutons()
    assert dialogue._btn_fermer.isEnabled() is False

    evenement = QCloseEvent()
    dialogue.closeEvent(evenement)
    assert evenement.isAccepted() is False


def test_reclaimable_is_empty():
    assert reclaimable_is_empty("0B (0%)") is True
    assert reclaimable_is_empty("") is True
    assert reclaimable_is_empty("1.567GB (100%)") is False


def test_worst_level_suit_la_gravite_metier():
    assert worst_level([]) == "ok"
    assert worst_level(["ok", "danger"]) == "danger"
    assert worst_level(["danger", "warning", "ok"]) == "danger"
    assert worst_level(["ok", "warning"]) == "warning"


# ------------------------------------------------ historique (brique 24)
def test_franchissement_seulement_au_changement():
    """Rien n'est tracé tant que le niveau ne bouge pas (sinon l'historique se
    remplirait tout seul à chaque rafraîchissement automatique)."""
    assert franchissement("warning", "warning") is None
    assert franchissement("ok", "ok") is None


def test_franchissement_premiere_mesure_muette():
    assert franchissement(None, "danger") is None
    assert franchissement(None, "ok") is None


def test_franchissement_degradation_et_retour():
    assert franchissement("ok", "warning") == "probleme"
    assert franchissement("warning", "danger") == "probleme"
    assert franchissement("danger", "ok") == "reussite"


def test_build_du_cmd_saute_lost_found():
    # Disque ext4 formaté par l'appli : `lost+found` (root 700) faisait sortir
    # `du` en code 1, et la carte affichait « — » au lieu de la taille.
    assert build_du_cmd("/mnt/sauvegardes") == (
        "du -sh --exclude=lost+found --exclude=coffre-hors-site /mnt/sauvegardes"
    )
