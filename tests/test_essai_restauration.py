"""Tests du test complet de restauration (core/essai_restauration.py).

Le point le plus surveillé : la surcharge ne laisse JAMAIS à la copie un port
publié, un dossier de la vraie application en écriture, ni un socket ; et le
nettoyage ne vise que le projet de test.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from core import backup_sources
from core import essai_restauration as essai

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")


def _fixture(nom: str) -> str:
    with open(os.path.join(FIXTURES, nom), encoding="utf-8") as f:
        return f.read()


def _source_nextcloud():
    return backup_sources.SourceSauvegarde(
        id="nextcloud", libelle="Nextcloud", maintenance="nextcloud_occ",
        archive=backup_sources.ArchiveSpec("nextcloud-app", "config data custom_apps",
                                           "/var/www/html", "exec"),
        base=backup_sources.BaseSpec("nextcloud-db"),
    )


def _plan(services=None, natures=None):
    services = services or essai.lire_config(_fixture("essai_compose_config.json"))[0]
    natures = natures if natures is not None else essai.lire_classement(
        _fixture("essai_classement.txt"))
    zones = essai.zones_restaurees(_source_nextcloud())
    return essai.plan_copie(services, natures, {"app": "nextcloud:31-apache",
                                                "db": "postgres:17", "cron": "nextcloud:31-apache"},
                            zones, "app", {"nc_html"}, {"proxy", "default"})


# ---------------------------------------------------------------- projet
def test_nom_projet_et_garde():
    nom = essai.nom_projet_test("20261229-150000")
    assert nom == "gs-test-restauration-20261229-150000"
    assert essai.est_projet_test(nom)
    for faux in ("", "nextcloud", "gs-test-restauration-", "gs-test-restauration-x",
                 "gs-test-restauration-1 nextcloud", "xgs-test-restauration-1"):
        assert not essai.est_projet_test(faux)
    with pytest.raises(ValueError):
        essai.nom_projet_test("2026; rm")


def test_meme_prefixe_que_le_bac_a_sable():
    restauration = pytest.importorskip("modules.restauration")
    assert restauration.PREFIXE_PROJET_TEST == essai.PREFIXE_PROJET_TEST


# ---------------------------------------------------------------- manifeste
def test_composantes_du_manifeste():
    source = _source_nextcloud()
    manifeste = {"artefacts": [
        {"fichier": "nextcloud_20261228-020000.tar.gz", "role": "fichiers", "format": "tar.gz"},
        {"fichier": "all_20261228-020000.sql.gz", "role": "base", "format": "postgres-sql.gz"},
        {"fichier": "redis-dump_20261228-020000.rdb.gz", "role": "base", "format": "redis"},
        {"fichier": "pile.tar.gz", "role": "stack", "format": "tar.gz"},
    ]}
    comp = essai.composantes_du_manifeste(manifeste, source)
    assert comp.archive == "nextcloud_20261228-020000.tar.gz"
    assert comp.postgres == "all_20261228-020000.sql.gz"
    assert comp.maria == ""
    assert comp.ignorees == ["redis-dump_20261228-020000.rdb.gz"]
    assert essai.conteneurs_de_la_source(source, comp) == ["nextcloud-app", "nextcloud-db"]


def test_zones_restaurees_refuse_remontee():
    source = _source_nextcloud()
    assert essai.zones_restaurees(source) == [
        "/var/www/html/config", "/var/www/html/data", "/var/www/html/custom_apps"]
    source.archive.chemins = "data ../../etc"
    with pytest.raises(ValueError):
        essai.zones_restaurees(source)


# ---------------------------------------------------------------- vraie stack
def test_lire_inspection():
    stack = essai.lire_inspection(_fixture("essai_inspection.txt"),
                                  ["nextcloud-app", "nextcloud-db"])
    assert stack.projet == "nextcloud"
    assert stack.dossier == "/opt/stacks/nextcloud"
    assert stack.fichiers == ["/opt/stacks/nextcloud/compose.yaml"]
    assert stack.services == {"nextcloud-app": "app", "nextcloud-db": "db"}


def test_lire_inspection_refus():
    with pytest.raises(ValueError, match="introuvable"):
        essai.lire_inspection(_fixture("essai_inspection.txt"), ["autre"])
    deux = ("/a|p1|app|/opt/stacks/a|/opt/stacks/a/compose.yaml\n"
            "/b|p2|db|/opt/stacks/b|/opt/stacks/b/compose.yaml\n")
    with pytest.raises(ValueError, match="plusieurs stacks"):
        essai.lire_inspection(deux, ["a", "b"])
    sans_compose = "/a||||\n"
    with pytest.raises(ValueError, match="Docker Compose"):
        essai.lire_inspection(sans_compose, ["a"])
    deja = ("/a|gs-test-restauration-20261229-150000|app|/opt/stacks/a|"
            "/opt/stacks/a/compose.yaml\n")
    with pytest.raises(ValueError, match="copie de test"):
        essai.lire_inspection(deja, ["a"])


def test_lire_config_ne_garde_que_la_structure():
    services, volumes, reseaux = essai.lire_config(_fixture("essai_compose_config.json"))
    assert sorted(services) == ["app", "cron", "db"]
    assert services["app"].ports == [80]
    assert volumes == {"nc_html", "nc_db"}
    assert reseaux == {"default", "proxy"}
    # Le mot de passe de l'environnement n'est gardé nulle part.
    assert "secret-de-test" not in repr(services)


def test_classement_des_binds():
    services = essai.lire_config(_fixture("essai_compose_config.json"))[0]
    chemins = essai.binds_a_classer(services)
    assert "/var/run/docker.sock" in chemins
    cmd = essai.build_classer_cmd(chemins)
    assert cmd.startswith("sh -c ")
    natures = essai.lire_classement(_fixture("essai_classement.txt"))
    assert natures["/var/run/docker.sock"] == "s"
    assert natures["/etc/localtime"] == "f"


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh absent")
def test_classement_reel(tmp_path):
    dossier = tmp_path / "d"
    dossier.mkdir()
    fichier = tmp_path / "f.txt"
    fichier.write_text("x")
    cmd = essai.build_classer_cmd([dossier.as_posix(), fichier.as_posix(),
                                   (tmp_path / "absent").as_posix()])
    sortie = subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout
    natures = essai.lire_classement(sortie)
    assert natures[dossier.as_posix()] == "d"
    assert natures[fichier.as_posix()] == "f"
    assert natures[(tmp_path / "absent").as_posix()] == "-"


# ---------------------------------------------------------------- la copie
def test_surcharge_isole_la_copie():
    plan = _plan()
    texte = plan.surcharge
    # Chaque service : ports, noms, étiquettes, réseau remplacés.
    for service in ("app", "cron", "db"):
        assert f'"{service}":' in texte
    assert texte.count("ports: !reset []") == 3
    assert texte.count("container_name: !reset null") == 3
    assert texte.count("labels: !reset {}") == 3
    assert texte.count("    networks: !override") == 3
    assert "internal: true" in texte
    # Jamais le socket Docker, jamais un dossier de la vraie stack en écriture.
    assert "docker.sock" not in texte
    assert "/opt/stacks/nextcloud/html" not in texte
    # Le réglage en lecture seule reste prêté, en lecture seule.
    assert '"/etc/localtime"' in texte
    bloc = texte.split('"/etc/localtime"', 1)[1].split("- type", 1)[0]
    assert "read_only: true" in bloc
    assert any("socket" in r for r in plan.reserves)


def test_surcharge_partage_les_volumes_partages():
    plan = _plan()
    texte = plan.surcharge
    # L'application et sa tâche planifiée montent le même dossier : un seul
    # volume de copie pour les deux.
    app = texte.split('"app":', 1)[1].split('"cron":', 1)[0]
    cron = texte.split('"cron":', 1)[1].split('"db":', 1)[0]
    vol_app = [l.split(":")[1].strip() for l in app.splitlines() if "source: gs_essai" in l]
    vol_cron = [l.split(":")[1].strip() for l in cron.splitlines() if "source: gs_essai" in l]
    assert vol_app and set(vol_cron) <= set(vol_app)
    # Clé de volume libre (« nc_html » est prise par la vraie stack).
    assert all(v.startswith("gs_essai_v") for v in plan.volumes)


def test_surcharge_ajoute_un_volume_pour_une_zone_non_montee():
    services = {"app": essai.Service("app", [], [80], False)}
    zones = ["/srv/data"]
    plan = essai.plan_copie(services, {}, {}, zones, "app", set(), set())
    assert '"/srv/data"' in plan.surcharge
    assert len(plan.volumes) == 1


def test_surcharge_signale_un_dossier_non_sauvegarde():
    services = {"app": essai.Service("app", [
        essai.Montage("bind", "/opt/stacks/x/data", "/data", False),
        essai.Montage("bind", "/opt/stacks/x/cache", "/cache", False),
    ], [8080], False)}
    natures = {"/opt/stacks/x/data": "d", "/opt/stacks/x/cache": "d"}
    plan = essai.plan_copie(services, natures, {}, ["/data"], "app", set(), set())
    assert "/opt/stacks/x" not in plan.surcharge
    assert any("/cache" in r for r in plan.reserves)
    assert not any("/data " in r for r in plan.reserves)


def test_surcharge_refuse_service_construit_sans_image():
    services = {"app": essai.Service("app", [], [], True)}
    with pytest.raises(ValueError, match="construit"):
        essai.plan_copie(services, {}, {}, [], "app", set(), set())


def test_surcharge_est_du_yaml_lisible():
    yaml = pytest.importorskip("yaml")

    class Chargeur(yaml.SafeLoader):
        pass

    for tag in ("!reset", "!override"):
        Chargeur.add_constructor(tag, lambda l, n: (
            l.construct_sequence(n) if isinstance(n, yaml.SequenceNode)
            else l.construct_mapping(n) if isinstance(n, yaml.MappingNode)
            else l.construct_scalar(n)))
    data = yaml.load(_plan().surcharge, Loader=Chargeur)
    assert set(data["services"]) == {"app", "cron", "db"}
    assert data["networks"]["gs_essai"]["internal"] is True


# ---------------------------------------------------------------- commandes
def _stack():
    return essai.Stack("nextcloud", "/opt/stacks/nextcloud",
                       ["/opt/stacks/nextcloud/compose.yaml"], {"nextcloud-app": "app"})


def test_commandes_de_la_copie_visent_le_projet_de_test():
    projet = essai.nom_projet_test("20261229-150000")
    cree = essai.build_creer_cmd(projet, _stack(), "/home/u/copie.override.yaml")
    assert cree.startswith(f"docker compose -p {projet} ")
    assert "--no-start" in cree and "--pull never" in cree and "--no-build" in cree
    assert cree.index("compose.yaml") < cree.index("copie.override.yaml")
    with pytest.raises(ValueError):
        essai.build_creer_cmd("nextcloud", _stack(), "/x.yaml")
    with pytest.raises(ValueError):
        essai.build_demarrer_cmd("nextcloud", _stack(), "/x.yaml")


def test_nettoyage_garde_et_etiquette():
    projet = essai.nom_projet_test("20261229-150000")
    cmd = essai.build_nettoyage_cmd(projet)
    # Plus de `docker compose down` : il relirait les fichiers compose de la
    # vraie stack. Seule l'étiquette du projet de test désigne ce qui part.
    assert "docker compose" not in cmd
    assert cmd.startswith(f"docker ps -aq --filter label=com.docker.compose.project={projet} ")
    # Jamais les fichiers de la vraie stack : seul le nom du projet de test compte.
    assert "compose.yaml" not in cmd and "--project-directory" not in cmd
    assert "rm -r" not in cmd and "prune" not in cmd
    for faux in ("nextcloud", "gs-test-restauration-", "", "gs-test-restauration-1;x"):
        with pytest.raises(ValueError):
            essai.build_nettoyage_cmd(faux)


def test_surcharge_retire_volumes_et_reseaux_de_la_vraie_stack():
    texte = _plan().surcharge
    assert "\nnetworks: !override\n" in texte
    assert "\nvolumes: !override\n" in texte


def test_effacer_surcharge_sans_rm_r():
    cmd = essai.build_effacer_surcharge_cmd("/home/u/w", "/home/u/w/copie.override.yaml")
    assert "rm -f --" in cmd and "rmdir" in cmd and "rm -r" not in cmd
    with pytest.raises(ValueError):
        essai.build_effacer_surcharge_cmd("/home/u/w", "/etc/passwd")


def test_restes():
    sortie = ("nextcloud\n\ngs-test-restauration-20261201-101010\n"
              "gs-test-restauration-pas-un-test\n")
    assert essai.lire_restes(sortie) == ["gs-test-restauration-20261201-101010"]


def test_version_compose():
    assert essai.version_compose_suffisante("2.29.7\n") == (True, "2.29.7")
    assert essai.version_compose_suffisante("v2.24.4") == (True, "2.24.4")
    assert essai.version_compose_suffisante("2.24.3")[0] is False
    assert essai.version_compose_suffisante("2.21.0-desktop.1")[0] is False
    assert essai.version_compose_suffisante("")[0] is False


def test_place():
    ok, besoin, libre = essai.place_suffisante("1000\n5000000000\n")
    assert ok and besoin == 2000 + essai.MARGE_PLACE_OCTETS and libre == 5000000000
    assert essai.place_suffisante("10000000000\n1000\n")[0] is False
    assert essai.place_suffisante("illisible")[0] is False


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh absent")
def test_place_reel(tmp_path):
    paquet = tmp_path / "p.gsbackup"
    paquet.write_bytes(b"x" * 10)
    sortie = subprocess.run(essai.build_place_cmd(paquet.as_posix()), shell=True,
                            capture_output=True, text=True).stdout
    assert sortie.splitlines()[0] == "10"


def test_sonde_http():
    projet = essai.nom_projet_test("20261229-150000")
    cmd = essai.build_sonde_http_cmd(projet, "app", 80, "debian:bookworm-slim")
    assert f"--network {projet}_gs_essai" in cmd
    assert "-p " not in cmd.split("bash -c")[0]
    with pytest.raises(ValueError):
        essai.build_sonde_http_cmd(projet, "app;rm", 80, "debian")
    assert essai.code_http("HTTP/1.1 302 Found\r\n") == 302
    assert essai.code_http("") == 0


def test_etats_et_comptes():
    etats = essai.lire_etats("a-app-1|running|Up 20 seconds (healthy)\nb|exited|Exited (0)\n")
    assert etats == [("a-app-1", "Up 20 seconds (healthy)"), ("b", "Exited (0)")]
    assert essai.lire_compte_fichiers("1234\n56789\n") == (1234, 56789)
    assert essai.lire_compte_fichiers("") == (-1, -1)
    assert essai.lire_bases("nextcloud|12345678\n\nbizarre\n") == [("nextcloud", 12345678)]


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh absent")
def test_attente_stabilite_reelle(tmp_path):
    """Le script d'attente lu par un vrai `sh`, avec un faux `docker`."""
    projet = essai.nom_projet_test("20261229-150000")
    faux = tmp_path / "docker"
    sortie_ps = tmp_path / "ps.txt"
    faux.write_text("#!/bin/sh\ncat \"$GS_PS\"\n")
    faux.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}",
               GS_PS=sortie_ps.as_posix())
    cmd = essai.build_attendre_stabilite_cmd(projet).replace("sleep 5", "sleep 0")
    sortie_ps.write_text(f"{projet}-app-1|exited|Exited (1) 2 seconds ago\n")
    assert subprocess.run(cmd, shell=True, env=env, capture_output=True).returncode == 2
    sortie_ps.write_text(f"{projet}-app-1|running|Up 9 seconds\n"
                         f"{projet}-init-1|exited|Exited (0) 9 seconds ago\n")
    assert subprocess.run(cmd, shell=True, env=env, capture_output=True).returncode == 0
    sortie_ps.write_text(f"{projet}-app-1|running|Up 9 seconds (health: starting)\n")
    assert subprocess.run(cmd, shell=True, env=env, capture_output=True).returncode == 3


# ---------------------------------------------------------------- verdict
def test_verdict():
    ok = essai.verdict({"demarree": True, "http": 200, "fichiers": (10, 2048),
                        "bases": [("nextcloud", 1024 ** 2)], "reserves": [], "nettoyee": True})
    assert ok[0] == "ok"
    reserve = essai.verdict({"demarree": True, "http": 200, "reserves": ["x"],
                             "nettoyee": True})
    assert reserve[0] == "warning"
    for mauvais in ({"demarree": False, "echec": "boum"},
                    {"demarree": True, "http": 502},
                    {"demarree": True, "http": 0},
                    {"demarree": True, "http": 200, "fichiers": (0, 0)},
                    {"demarree": True, "http": 200, "bases": []}):
        assert essai.verdict(mauvais)[0] == "danger"
    texte = "\n".join(essai.verdict({"demarree": True, "http": 200, "nettoyee": False})[1])
    assert "pas pu être entièrement supprimée" in texte


def test_textes_sans_mot_interne():
    """Ce que l'utilisateur lit ne parle ni de brique ni de projet compose."""
    _niveau, lignes = essai.verdict({"demarree": True, "http": 200, "reserves": [],
                                     "nettoyee": True})
    texte = json.dumps(lignes, ensure_ascii=False).lower()
    assert "brique" not in texte


# ------------------------------------------------- corrections de relecture
def test_dossier_systeme_ou_a_socket_jamais_prete():
    services = {"app": essai.Service("app", [
        essai.Montage("bind", "/var/run", "/var/run", False),
        essai.Montage("bind", "/opt/agent", "/agent", True),
        essai.Montage("bind", "/opt/conf", "/conf", True),
    ], [80], False)}
    natures = {"/var/run": "d", "/opt/agent": "S", "/opt/conf": "d"}
    plan = essai.plan_copie(services, natures, {"app": "x:1"}, [], "app", set(), set())
    assert '"/var/run"' not in plan.surcharge and '"/opt/agent"' not in plan.surcharge
    assert '"/opt/conf"' in plan.surcharge
    assert len([r for r in plan.reserves if "/var/run" in r or "/opt/agent" in r]) == 2
    assert essai.jamais_prete("/var/lib/docker") and not essai.jamais_prete("/opt/conf")
    assert essai.lire_classement("S|/opt/agent\n") == {"/opt/agent": "S"}


@pytest.mark.skipif(shutil.which("sh") is None or shutil.which("find") is None,
                    reason="sh absent")
def test_classement_reel_dossier_a_socket(tmp_path):
    import socket
    dossier = tmp_path / "s"
    dossier.mkdir()
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind((dossier / "agent.sock").as_posix())
        sortie = subprocess.run(essai.build_classer_cmd([dossier.as_posix()]), shell=True,
                                capture_output=True, text=True).stdout
    finally:
        sock.close()
    assert essai.lire_classement(sortie)[dossier.as_posix()] == "S"


def test_reseau_sans_acces_au_serveur_et_limites():
    plan = essai.plan_copie(*_plan_args(), memoire={"app": 1024 ** 3, "db": 512 * 1024 ** 2},
                            version_compose=(2, 24, 4))
    texte = plan.surcharge
    assert 'com.docker.network.bridge.inhibit_ipv4: "true"' in texte
    assert 'mem_limit: "1024m"' in texte and 'mem_limit: "512m"' in texte
    for cle in ("security_opt", "sysctls", "extra_hosts", "userns_mode", "cgroup"):
        assert f"{cle}: !reset" in texte
    assert "gpus:" not in texte
    assert "gpus: !reset" in essai.plan_copie(*_plan_args(), version_compose=(2, 30, 0)).surcharge


def _plan_args():
    services = essai.lire_config(_fixture("essai_compose_config.json"))[0]
    natures = essai.lire_classement(_fixture("essai_classement.txt"))
    return (services, natures, {"app": "nextcloud:31-apache", "db": "postgres:17",
                                "cron": "nextcloud:31-apache"},
            essai.zones_restaurees(_source_nextcloud()), "app", {"nc_html"}, {"proxy"})


def test_memoire():
    sortie = "6291456\napp|412.5MiB / 7.6GiB\ndb|1.5GiB / 7.6GiB\n"
    limites, total, dispo = essai.limites_memoire(sortie, ["app", "cron", "db"])
    assert dispo == 6291456 * 1024
    assert limites["cron"] == essai.MEMOIRE_MIN_SERVICE        # pas en marche
    assert limites["app"] == 2 * int(412.5 * 1024 ** 2)
    assert limites["db"] == 3 * 1024 ** 3
    assert essai.memoire_suffisante(total, dispo)
    assert not essai.memoire_suffisante(total, total)
    assert not essai.memoire_suffisante(1, -1)
    assert essai.octets_docker("12kB") == 12000 and essai.octets_docker("?") == -1
    assert "MemAvailable" in essai.build_memoire_cmd("nextcloud")


def test_conteneurs_jetables_etiquetes():
    projet = essai.nom_projet_test("20261229-150000")
    etiquette = f"--label com.docker.compose.project={projet}"
    assert etiquette in essai.build_sonde_http_cmd(projet, "app", 80, "debian:bookworm-slim")
    assert etiquette in essai.build_compter_fichiers_cmd(f"{projet}-app-1", "/var/www/html",
                                                         ["data"], "debian", projet)
    assert etiquette in essai.build_hote_injoignable_cmd(projet, "debian", 2222)
    with pytest.raises(ValueError):
        essai.etiqueter("docker run --rm x", "nextcloud")


def test_filet_de_securite():
    projet = essai.nom_projet_test("20261229-150000")
    cmd = essai.build_filet_cmd(projet)
    assert cmd.startswith("nohup setsid sh -c ")
    # Après une heure SANS activité, pas après un délai fixe.
    assert f"sleep {essai.PAS_FILET_S}; do" in cmd
    assert f'-ge {essai.INACTIVITE_FILET_S // essai.PAS_FILET_S} ]' in cmd
    assert f" {essai.MARQUE_FILET}{projet} " in cmd
    assert 'kill -0 "$k"' in cmd                 # lancement vérifié
    assert essai.build_nettoyage_cmd(projet)[:40] in cmd


def _faux_outils(tmp_path, ps: str, docker: str = ""):
    (tmp_path / "ps.txt").write_text(ps)
    (tmp_path / "docker.txt").write_text(docker)
    for nom, fichier in (("ps", "ps.txt"), ("docker", "docker.txt")):
        outil = tmp_path / nom
        outil.write_text(f"#!/bin/sh\ncat {(tmp_path / fichier).as_posix()}\n")
        outil.chmod(0o755)
    return dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}")


@pytest.mark.skipif(shutil.which("sh") is None or shutil.which("awk") is None,
                    reason="sh absent")
def test_restes_activite_et_filet_reels(tmp_path):
    """Le script des restes lu par un vrai sh, avec de faux `ps` et `docker`."""
    a = essai.nom_projet_test("20261229-150000")
    b = essai.nom_projet_test("20261229-160000")
    ps = (f"sh -c docker run --rm --label com.docker.compose.project={a} x tar\n"
          f"sh -c P={b}; while sleep 300; do ... gs-filet-{b}\n"
          "sshd: yannis\n")
    env = _faux_outils(tmp_path, ps, f"nextcloud\n{a}\n{b}\n")
    sortie = subprocess.run(essai.build_restes_cmd(), shell=True, env=env,
                            capture_output=True, text=True).stdout
    etats = essai.lire_etat_restes(sortie)
    assert etats == {a: {"actif": True, "filet": False}, b: {"actif": False, "filet": True}}


@pytest.mark.skipif(shutil.which("sh") is None or shutil.which("awk") is None,
                    reason="sh absent")
def test_activite_vue_par_le_filet_reelle(tmp_path):
    projet = essai.nom_projet_test("20261229-150000")
    test = f"ps -ww -eo args= | P={projet} {essai._awk_actif()}"
    actif = _faux_outils(tmp_path, f"bash -c docker exec {projet}-db-1 psql\n")
    assert subprocess.run(test, shell=True, env=actif).returncode == 0
    # Le filet lui-même ne compte pas comme une activité.
    seul = _faux_outils(tmp_path, f"sh -c P={projet}; while … gs-filet-{projet}\n")
    assert subprocess.run(test, shell=True, env=seul).returncode == 1


def test_diagnostic_et_verdict_non_concluant():
    projet = essai.nom_projet_test("20261229-150000")
    assert "State.OOMKilled" in essai.build_diagnostic_cmd(projet)
    with pytest.raises(ValueError):
        essai.build_diagnostic_cmd("nextcloud")
    assert essai.lire_diagnostic("n|3\noom|x-app-1\n") == (3, ["x-app-1"])
    assert essai.lire_diagnostic("") == (-1, [])
    oom = essai.verdict({"demarree": False, "echec": "boum", "oom": ["x-app-1"]})
    assert oom[0] == "danger" and "manqué de mémoire" in oom[1][0]
    assert "PAS redémarré" not in oom[1][0]
    partie = essai.verdict({"demarree": False, "echec": "boum", "disparue": True})
    assert partie[0] == "danger" and "supprimée pendant le test" in partie[1][0]


def test_surcharge_retire_les_reglages_memoire():
    texte = essai.plan_copie(*_plan_args()).surcharge
    for cle in ("memswap_limit", "mem_reservation", "oom_score_adj", "oom_kill_disable"):
        assert texte.count(f"    {cle}: !reset null") == 3


@pytest.mark.skipif(shutil.which("sh") is None or shutil.which("find") is None,
                    reason="sh absent")
def test_classement_lien_et_dossier_illisible(tmp_path):
    import socket
    cible = tmp_path / "cible"
    cible.mkdir()
    lien = tmp_path / "lien"
    lien.symlink_to(cible, target_is_directory=True)
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind((cible / "agent.sock").as_posix())
        sortie = subprocess.run(essai.build_classer_cmd([lien.as_posix()]), shell=True,
                                capture_output=True, text=True).stdout
    finally:
        sock.close()
    assert essai.lire_classement(sortie)[lien.as_posix()] == "S"
    if hasattr(os, "geteuid") and os.geteuid() != 0:   # root lit tout
        ferme = tmp_path / "d" / "prive"
        ferme.mkdir(parents=True)
        ferme.chmod(0)
        try:
            sortie = subprocess.run(essai.build_classer_cmd([(tmp_path / "d").as_posix()]),
                                    shell=True, capture_output=True, text=True).stdout
        finally:
            ferme.chmod(0o755)
        assert essai.lire_classement(sortie)[(tmp_path / "d").as_posix()] == "S"


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("timeout") is None,
                    reason="bash absent")
def test_hote_injoignable_reel(tmp_path):
    """Le script de la sonde, lu par un vrai bash, sans Docker : un port qui
    écoute fait échouer, un port fermé passe."""
    import socket
    projet = essai.nom_projet_test("20261229-150000")
    cmd = essai.build_hote_injoignable_cmd(projet, "debian", 2222)
    script = cmd.split("bash -c ", 1)[1].rsplit(" sonde ", 1)[0]
    import shlex as _shlex
    script = _shlex.split(script)[0]
    serveur = socket.socket()
    serveur.bind(("127.0.0.1", 0))
    serveur.listen(1)
    port = serveur.getsockname()[1]
    try:
        vide = tmp_path / "route-vide"
        vide.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n")
        ouvert = subprocess.run(["bash", "-c", script, "sonde", str(port), "127.0.0.1",
                                 vide.as_posix()], capture_output=True, text=True)
    finally:
        serveur.close()
    assert ouvert.returncode == 1 and "isolement incomplet" in ouvert.stderr
    # Sans route par défaut (table vide) et sans port ouvert : passe.
    table = tmp_path / "route"
    table.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                     "eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n")
    ports = " ".join(str(p) for p in essai.PORTS_HOTE_ESSAYES)
    ferme = subprocess.run(["bash", "-c", script.replace(f" {ports};", ";"), "sonde",
                            str(port), "127.0.0.1", table.as_posix()], capture_output=True)
    assert ferme.returncode == 0
    # Une route par défaut suffit à refuser.
    table.write_text(table.read_text() + "eth0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\n")
    route = subprocess.run(["bash", "-c", script, "sonde", str(port), "127.0.0.1",
                            table.as_posix()], capture_output=True, text=True)
    assert route.returncode == 1 and "route" in route.stderr


def test_service_web():
    s = {"app": essai.Service("app", [], [], False), "db": essai.Service("db", [], [5432], False),
         "web": essai.Service("web", [], [80], False)}
    assert essai.service_web(s, "app") == "web"
    s["app"] = essai.Service("app", [], [9000], False)
    assert essai.service_web(s, "app") == "app"
    assert essai.service_web({"x": essai.Service("x", [], [], False)}, "x") == ""


def test_verdict_codes_http():
    base = {"demarree": True, "reserves": [], "nettoyee": True}
    assert essai.verdict(dict(base, http=302))[0] == "ok"
    assert essai.verdict(dict(base, http=401))[0] == "ok"
    avert = essai.verdict(dict(base, http=400))
    assert avert[0] == "warning" and any("refuse la demande" in l for l in avert[1])
    assert essai.verdict(dict(base, http=503))[0] == "danger"
