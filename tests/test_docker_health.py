"""Tests de la brique 41 — santé applicative des conteneurs (logique pure).

Couvre :
  * `extract_health` sur les quatre formes du champ Status ;
  * l'enrichissement de `parse_docker_ps` avec la santé, sur la fixture partagée ;
  * `parse_docker_inspect` (valeurs exactes, id optionnel, robustesse) ;
  * `containers_en_difficulte` (sélection, motifs, priorité, nuance du
    RestartCount cumulatif) ;
  * les parseurs de la carte Santé : `parse_daemon_actif`, `parse_log_sizes`.

Importer `modules.sante` charge PySide6 mais n'instancie aucun widget.
"""
import os

from core.docker_api import (
    ContainerState,
    containers_en_difficulte,
    extract_health,
    parse_docker_inspect,
    parse_docker_ps,
)
from core.diagnostic import SEUIL_LOG_MO
from modules.sante import (
    build_docker_inspect_cmd,
    humaniser_octets,
    inspect_result_available,
    log_level,
    parse_daemon_actif,
    parse_daemon_state,
    parse_log_sizes,
    worst_level,
)

_MO = 1024 * 1024

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(name: str) -> str:
    with open(os.path.join(_FIXTURES, name), "r", encoding="utf-8") as fh:
        return fh.read()


# --------------------------------------------------------------- extract_health
def test_extract_health_quatre_formes():
    assert extract_health("Up 3 days (healthy)") == "healthy"
    assert extract_health("Up 2 hours (unhealthy)") == "unhealthy"
    assert extract_health("Up 5 seconds (health: starting)") == "starting"
    assert extract_health("Up 5 days") == ""


def test_extract_health_ne_confond_pas_le_code_de_sortie():
    # « (137) » d'un « Exited (137) » ne doit PAS être pris pour une santé.
    assert extract_health("Exited (137) 3 hours ago") == ""


def test_extract_health_vide_ne_leve_pas():
    assert extract_health("") == ""


def test_parse_docker_ps_porte_la_sante():
    par_nom = {c.name: c for c in parse_docker_ps(_fixture("docker_ps.txt"))}
    assert par_nom["nextcloud-app-1"].health == "unhealthy"
    assert par_nom["postgres-db-1"].health == "healthy"
    assert par_nom["glance"].health == "starting"
    assert par_nom["dockge"].health == ""  # pas de HEALTHCHECK


# ---------------------------------------------------------- parse_docker_inspect
def test_parse_inspect_valeurs_exactes():
    par_nom = {e.name: e for e in parse_docker_inspect(_fixture("docker_inspect_sante.txt"))}
    assert len(par_nom) == 8

    cron = par_nom["nextcloud-cron-1"]
    assert cron.oom_killed is True
    assert cron.exit_code == 137
    assert cron.status == "exited"
    assert cron.restart_count == 5

    app = par_nom["nextcloud-app-1"]
    assert app.health == "unhealthy"
    assert app.status == "running"
    assert app.id.startswith("c3d4e5f6a1b2")

    assert par_nom["glance"].health == "starting"
    assert par_nom["postgres-db-1"].health == "healthy"
    # « - » (pas de HEALTHCHECK) devient "".
    assert par_nom["dockge"].health == ""


def test_parse_inspect_robustesse():
    assert parse_docker_inspect("") == []
    # Trois lignes : une tronquée (moins de 4 champs), une au JSON illisible,
    # une valide. Seule la valide ressort, sans lever.
    sortie = (
        "/tronquee|0|abc\n"
        '/casse|1|def|{ pas du json\n'
        '/ok|2|deadbeef123|{"Status":"running","ExitCode":0,"OOMKilled":false}\n'
    )
    etats = parse_docker_inspect(sortie)
    assert len(etats) == 1
    assert etats[0].name == "ok"
    assert etats[0].id == "deadbeef123"
    assert etats[0].restart_count == 2


def test_parse_inspect_sante_absente_ne_plante_pas():
    # Le cœur du bug du 12/08 : un conteneur SANS bloc Health doit donner
    # health="" et surtout ne rien faire échouer.
    sortie = '/x|0|id0|{"Status":"running","ExitCode":0,"OOMKilled":false}\n'
    (etat,) = parse_docker_inspect(sortie)
    assert etat.health == ""
    assert etat.status == "running"


# ------------------------------------------------------ containers_en_difficulte
def test_difficulte_selection_depuis_la_fixture():
    etats = parse_docker_inspect(_fixture("docker_inspect_sante.txt"))
    motifs = {e.name: motif for e, motif in containers_en_difficulte(etats)}
    # Deux difficultés : l'OOM et le unhealthy. Le « starting » (glance) est
    # transitoire, les autres sont sains.
    assert set(motifs) == {"nextcloud-cron-1", "nextcloud-app-1"}
    assert motifs["nextcloud-cron-1"] == "tué (mémoire saturée)"
    assert motifs["nextcloud-app-1"] == "en mauvaise santé"


def test_difficulte_priorite_oom_sur_le_reste():
    # OOM ET restarting ET unhealthy à la fois : l'OOM prime.
    etat = ContainerState("x", restart_count=9, exit_code=137, oom_killed=True,
                          health="unhealthy", status="restarting")
    (_, motif), = containers_en_difficulte([etat])
    assert motif == "tué (mémoire saturée)"


def test_difficulte_restarting_est_une_boucle():
    etat = ContainerState("x", restart_count=42, exit_code=1, oom_killed=False,
                          health="", status="restarting")
    (_, motif), = containers_en_difficulte([etat])
    assert motif == "redémarre en boucle"


def test_difficulte_exited_sur_erreur():
    etat = ContainerState("x", restart_count=0, exit_code=2, oom_killed=False,
                          health="", status="exited")
    (_, motif), = containers_en_difficulte([etat])
    assert motif == "arrêté sur erreur (code 2)"


def test_difficulte_exited_propre_pas_signale():
    # Un arrêt voulu (code 0) n'est PAS une difficulté.
    etat = ContainerState("x", 0, 0, False, "", "exited")
    assert containers_en_difficulte([etat]) == []


def test_difficulte_restart_count_cumulatif_seul_ne_compte_pas():
    # Un conteneur qui TOURNE avec un RestartCount élevé (redémarrages passés)
    # mais qui n'est pas « restarting » n'est PAS en difficulté : le compteur
    # est cumulatif, il ne prouve pas un bouclage actuel.
    etat = ContainerState("x", restart_count=99, exit_code=0, oom_killed=False,
                          health="healthy", status="running")
    assert containers_en_difficulte([etat]) == []


# --------------------------------------------------------------- parseurs Santé
def test_parse_daemon_actif():
    assert parse_daemon_actif("active\n") is True
    assert parse_daemon_actif("inactive\n") is False
    assert parse_daemon_actif("failed") is False
    assert parse_daemon_actif("") is False


def test_parse_daemon_state_distingue_arret_et_lecture_impossible():
    assert parse_daemon_state("active\n") is True
    assert parse_daemon_state("inactive\n") is False
    assert parse_daemon_state("failed\n") is False
    assert parse_daemon_state("") is None
    assert parse_daemon_state("permission denied") is None


def test_inspection_vide_exige_un_marqueur_explicite():
    assert inspect_result_available(0, "@@AUCUN_CONTENEUR\n", []) is True
    assert inspect_result_available(0, "", []) is False
    assert inspect_result_available(1, "@@AUCUN_CONTENEUR\n", []) is False
    assert "@@AUCUN_CONTENEUR" in build_docker_inspect_cmd()


def test_parse_log_sizes_extrait_id_et_octets_dans_l_ordre():
    entrees = parse_log_sizes(_fixture("du_container_logs.txt"))
    assert len(entrees) == 3
    # Ordre décroissant conservé (le plus gros d'abord).
    assert [o for _cid, o in entrees] == [536870912, 104857600, 52428800]
    assert entrees[0][0].startswith("c3d4e5f6a1b2")


def test_parse_log_sizes_ignore_les_lignes_illisibles():
    assert parse_log_sizes("") == []
    assert parse_log_sizes("du: cannot access '...'\n") == []


def test_humaniser_octets():
    assert humaniser_octets(0) == "0 o"
    assert humaniser_octets(512) == "512 o"
    assert humaniser_octets(536870912) == "512.0 Mo"


def test_log_level_bornes():
    # 6 Mo (le cas de Yannis) : parfaitement normal, aucun geste attendu.
    assert log_level(6 * _MO) == "ok"
    # Juste sous le seuil partagé (50 Mo) → encore ok ; au seuil → volumineux.
    assert log_level((SEUIL_LOG_MO - 1) * _MO) == "ok"
    assert log_level(SEUIL_LOG_MO * _MO) == "warning"
    # Au-delà du gigaoctet → rouge (remplit le disque à lui seul).
    assert log_level(2 * 1024 * _MO) == "danger"


def test_fixture_du_container_logs_declenche_les_routes():
    """La fixture --fake porte au moins un journal au-dessus du seuil.

    Le « pire » niveau des tailles de la fixture n'est donc pas « ok » : c'est
    exactement la condition qui, dans `_render_logs`, fait apparaître les deux
    renvois (« Vider un journal (Dépannage) » / « Configurer la rotation
    (Audit) »). On la verrouille ici — plutôt qu'à l'œil en --fake — pour que ce
    scénario reste exercé et ne dérive pas vers un jeu de tailles toutes anodines
    (cf. CLAUDE.md, « faire consommer ces fixtures par pytest »).
    """
    tailles = parse_log_sizes(_fixture("du_container_logs.txt"))
    assert tailles, "la fixture doit contenir au moins un journal"
    pire = worst_level(log_level(octets) for _cid, octets in tailles)
    assert pire != "ok"
