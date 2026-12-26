"""Tests du parsing Docker (core/docker_api) — sans Qt.

Utilise les fixtures réelles du mode --fake pour rester fidèle aux sorties
attendues, plus quelques cas limites (JSON corrompu, sortie vide).
"""
import os

from core.docker_api import (
    BindMount,
    ContainerInfo,
    ContainerStats,
    MountInfo,
    build_inspect_mounts_cmd,
    calculer_base_et_chemins,
    chemin_probablement_bruyant,
    group_by_stack,
    parse_docker_binds,
    parse_docker_mounts,
    parse_docker_ps,
    parse_docker_stats,
    parse_labels,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _lire(nom: str) -> str:
    with open(os.path.join(_FIXTURES, nom), "r", encoding="utf-8") as fh:
        return fh.read()


# --------------------------------------------------------------- parse_labels
def test_parse_labels_decoupe_kv():
    labels = parse_labels(
        "com.docker.compose.project=nextcloud,com.docker.compose.service=app"
    )
    assert labels["com.docker.compose.project"] == "nextcloud"
    assert labels["com.docker.compose.service"] == "app"


def test_parse_labels_vide():
    assert parse_labels("") == {}
    assert parse_labels("sans_egal") == {}


# ------------------------------------------------------------- parse_docker_ps
def test_ps_compte_les_conteneurs():
    containers = parse_docker_ps(_lire("docker_ps.txt"))
    assert len(containers) == 8
    assert all(isinstance(c, ContainerInfo) for c in containers)


def test_ps_labels_compose_extraits():
    containers = parse_docker_ps(_lire("docker_ps.txt"))
    par_nom = {c.name: c for c in containers}
    nc = par_nom["nextcloud-app-1"]
    assert nc.stack == "nextcloud"
    assert nc.service == "app"
    assert nc.compose_file == "/opt/stacks/nextcloud/compose.yaml"
    assert nc.compose_dir == "/opt/stacks/nextcloud"


def test_ps_etat_running_et_exited():
    containers = parse_docker_ps(_lire("docker_ps.txt"))
    par_nom = {c.name: c for c in containers}
    assert par_nom["dockge"].running is True
    assert par_nom["dockge"].state == "running"
    cron = par_nom["nextcloud-cron-1"]
    assert cron.running is False
    assert cron.state == "exited"
    assert "Exited" in cron.status_text


def test_ps_ports_conserves():
    containers = parse_docker_ps(_lire("docker_ps.txt"))
    par_nom = {c.name: c for c in containers}
    assert "5432" in par_nom["postgres-db-1"].ports


def test_ps_conteneur_hors_stack():
    containers = parse_docker_ps(_lire("docker_ps.txt"))
    par_nom = {c.name: c for c in containers}
    assert par_nom["watchtower"].stack == ""
    assert par_nom["watchtower"].service == ""


def test_ps_groupes_par_stack():
    containers = parse_docker_ps(_lire("docker_ps.txt"))
    groups = group_by_stack(containers)
    assert set(groups) >= {"dockge", "npm", "nextcloud", "postgres", "glance", "listmonk", ""}
    assert len(groups["nextcloud"]) == 2  # app + cron
    assert groups[""][0].name == "watchtower"


def test_ps_sortie_vide_donne_liste_vide():
    assert parse_docker_ps("") == []
    assert parse_docker_ps("   \n  \n") == []


def test_ps_ligne_corrompue_ignoree_sans_lever():
    good = _lire("docker_ps.txt").splitlines()[0]
    mixte = "\n".join([good, "{ceci n'est pas du json", "", good])
    containers = parse_docker_ps(mixte)
    assert len(containers) == 2  # les deux lignes valides, la corrompue ignorée


# ---------------------------------------------------------- parse_docker_stats
def test_stats_parse_cpu_float_et_mem():
    stats = parse_docker_stats(_lire("docker_stats.txt"))
    assert isinstance(stats, dict)
    dockge = stats["dockge"]
    assert isinstance(dockge, ContainerStats)
    assert dockge.cpu_pct == 0.15
    assert dockge.mem_pct == 1.20
    assert dockge.mem_used == "48.2MiB"  # partie avant le « / »


def test_stats_sortie_vide():
    assert parse_docker_stats("") == {}


def test_stats_ligne_corrompue_ignoree():
    good = _lire("docker_stats.txt").splitlines()[0]
    mixte = "\n".join(["pas du json", good])
    stats = parse_docker_stats(mixte)
    assert list(stats) == ["dockge"]


def test_stats_pourcentage_illisible_donne_zero():
    ligne = '{"Name":"x","CPUPerc":"--","MemPerc":"--","MemUsage":"0B / 0B"}'
    stats = parse_docker_stats(ligne)
    assert stats["x"].cpu_pct == 0.0
    assert stats["x"].mem_pct == 0.0


# ----------------------------------------------------------- parse_docker_binds
def test_binds_ne_retient_que_le_type_bind():
    binds = parse_docker_binds(_lire("docker_inspect_mounts.txt"))
    assert all(isinstance(b, BindMount) for b in binds)
    # npm-app-1 et listmonk-app-1 n'ont qu'un montage de type "volume" : aucun bind.
    noms = {b.container for b in binds}
    assert "npm-app-1" not in noms
    assert "listmonk-app-1" not in noms


def test_binds_nom_sans_slash_de_tete():
    binds = parse_docker_binds(_lire("docker_inspect_mounts.txt"))
    par_conteneur = {b.container for b in binds}
    assert "dockge" in par_conteneur
    assert "/dockge" not in par_conteneur


def test_binds_lecture_seule_detectee():
    binds = parse_docker_binds(_lire("docker_inspect_mounts.txt"))
    localtime = [b for b in binds if b.destination == "/etc/localtime"][0]
    assert localtime.read_only is True
    data = [b for b in binds if b.container == "dockge" and b.destination == "/opt/stacks"][0]
    assert data.read_only is False


def test_binds_plusieurs_montages_meme_conteneur():
    binds = parse_docker_binds(_lire("docker_inspect_mounts.txt"))
    postgres = [b for b in binds if b.container == "postgres-db-1"]
    assert len(postgres) == 2


def test_binds_sortie_vide_donne_liste_vide():
    assert parse_docker_binds("") == []


def test_binds_ligne_sans_json_ignoree_sans_lever():
    binds = parse_docker_binds("pas de barre verticale ici\n/x|pas du json")
    assert binds == []


# --------------------------------------------------------- parse_docker_mounts
def test_mounts_garde_les_deux_types():
    mounts = parse_docker_mounts(_lire("docker_inspect_mounts.txt"))
    assert all(isinstance(m, MountInfo) for m in mounts)
    types = {m.type for m in mounts}
    assert types == {"bind", "volume"}


def test_mounts_volume_porte_le_nom_du_volume_en_source():
    mounts = parse_docker_mounts(_lire("docker_inspect_mounts.txt"))
    npm = [m for m in mounts if m.container == "npm-app-1"][0]
    assert npm.type == "volume"
    assert "npm_data" in npm.source


def test_mounts_sortie_vide_donne_liste_vide():
    assert parse_docker_mounts("") == []


# ------------------------------------------------- chemin_probablement_bruyant
def test_chemin_bruyant_detecte_les_segments_connus():
    assert chemin_probablement_bruyant("/var/log")
    assert chemin_probablement_bruyant("/app/tmp/upload")
    assert chemin_probablement_bruyant("/var/www/html/data/cache")


def test_chemin_bruyant_faux_pour_un_chemin_normal():
    assert not chemin_probablement_bruyant("/var/www/html/config")
    assert not chemin_probablement_bruyant("/var/www/html/data")


# ------------------------------------------------------- build_inspect_mounts_cmd
def test_build_inspect_mounts_cmd_quote_le_conteneur():
    cmd = build_inspect_mounts_cmd("mon conteneur")
    assert cmd == (
        "docker inspect --format '{{.Name}}|{{json .Mounts}}' 'mon conteneur'"
    )


# ------------------------------------------------------ calculer_base_et_chemins
def test_calculer_base_une_seule_destination():
    # Le dossier PARENT devient la base, le nom du montage devient le chemin —
    # la même convention que les sources pré-déclarées du catalogue (base=parent,
    # chemins=nom de dossier), jamais un chemin ".".
    base, chemins = calculer_base_et_chemins(["/listmonk/uploads"])
    assert base == "/listmonk"
    assert chemins == ["uploads"]


def test_calculer_base_une_seule_destination_a_la_racine():
    # Une destination sans parent (la racine elle-même) n'a nulle part où
    # remonter : elle reste sa propre base, chemin ".".
    base, chemins = calculer_base_et_chemins(["/"])
    assert base == "/"
    assert chemins == ["."]


def test_calculer_base_prefixe_commun():
    # Cas Nextcloud typique : deux montages sous le même dossier.
    base, chemins = calculer_base_et_chemins(
        ["/var/www/html/config", "/var/www/html/data"]
    )
    assert base == "/var/www/html"
    assert sorted(chemins) == ["config", "data"]


def test_calculer_base_sans_rien_en_commun_retombe_sur_la_racine():
    base, chemins = calculer_base_et_chemins(["/var/www/html", "/etc/localtime"])
    assert base == "/"
    assert sorted(chemins) == ["etc/localtime", "var/www/html"]


def test_calculer_base_liste_vide():
    assert calculer_base_et_chemins([]) == ("", [])


def test_calculer_base_doublons_ignores():
    base, chemins = calculer_base_et_chemins(["/data", "/data"])
    assert base == "/"
    assert chemins == ["data"]
