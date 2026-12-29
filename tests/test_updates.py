"""Tests de la brique 05 (Mises à jour) — logique pure, sans widgets Qt.

Couvre : la fusion des stacks (running + arrêtées, priorité aux labels), la
lecture du digest d'index distant, la comparaison de digests (3 cas + la
régression du faux « MAJ dispo » universel), le statut agrégé d'une stack, et
la construction des commandes compose (quoting des chemins avec espaces).
"""
import json
import os
from types import SimpleNamespace

from core.docker_api import parse_docker_ps
from core.updates import (
    PAQUETS_BUILDX,
    StackInfo,
    build_apt_policy_buildx_cmd,
    build_buildx_version_cmd,
    buildx_est_absent,
    build_compose_pull_cmd,
    build_compose_config_cmd,
    build_compose_up_cmd,
    build_compose_update_cmd,
    build_find_stacks_cmd,
    build_index_digest_cmd,
    build_inspect_digests_batch_cmd,
    build_inspect_digests_cmd,
    build_install_buildx_cmd,
    build_latest_version_cmd,
    build_runtime_image_ids_batch_cmd,
    build_runtime_image_ids_cmd,
    compare_digests,
    compare_pinned_with_latest,
    compare_runtime_image,
    image_majeur_suivant,
    image_tag_latest_cible,
    image_tag_suivi,
    merge_stacks,
    paquet_buildx,
    parse_index_digest,
    parse_latest_version,
    parse_local_image_state,
    parse_local_images_state,
    parse_compose_services,
    parse_runtime_image_ids,
    stack_update_status,
    statuts_par_image,
    unique_images,
    unique_pinned_images,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(name: str) -> str:
    with open(os.path.join(_FIXTURES, name), "r", encoding="utf-8") as fh:
        return fh.read()


# ----------------------------------------------------------------- merge_stacks
def test_merge_stacks_fusionne_running_et_arretees():
    containers = parse_docker_ps(_fixture("docker_ps.txt"))
    stacks = merge_stacks(containers, _fixture("find_stacks.txt"), "/opt/stacks")
    names = [s.name for s in stacks]

    # Toutes les stacks du ps + la stack arrêtée du find (vaultwarden), triées.
    assert names == [
        "dockge",
        "glance",
        "listmonk",
        "nextcloud",
        "npm",
        "postgres",
        "vaultwarden",
    ]
    # watchtower est hors stack (aucun label compose) → absent.
    assert "watchtower" not in names


def test_merge_stacks_stack_arretee_marquee_non_running():
    containers = parse_docker_ps(_fixture("docker_ps.txt"))
    stacks = merge_stacks(containers, _fixture("find_stacks.txt"), "/opt/stacks")
    vault = next(s for s in stacks if s.name == "vaultwarden")
    assert vault.running is False
    assert vault.services == []
    assert vault.compose_file == "/opt/stacks/vaultwarden/compose.yaml"
    assert vault.compose_dir == "/opt/stacks/vaultwarden"


def test_merge_stacks_regroupe_services_et_images():
    containers = parse_docker_ps(_fixture("docker_ps.txt"))
    stacks = merge_stacks(containers, _fixture("find_stacks.txt"), "/opt/stacks")
    nc = next(s for s in stacks if s.name == "nextcloud")
    assert nc.running is True
    assert nc.services == ["app", "cron"]
    # app et cron partagent la même image → dédupliquée.
    assert nc.images == ["nextcloud:29-apache"]


def test_merge_stacks_priorite_aux_labels():
    # Le conteneur donne compose.yaml ; le find prétend docker-compose.yml : les
    # labels doivent l'emporter.
    containers = parse_docker_ps(
        '{"Names":"app","Image":"img:1","State":"running",'
        '"Labels":"com.docker.compose.project=demo,'
        "com.docker.compose.service=web,"
        "com.docker.compose.project.config_files=/opt/stacks/demo/compose.yaml,"
        'com.docker.compose.project.working_dir=/opt/stacks/demo"}'
    )
    find_out = "/opt/stacks/demo/docker-compose.yml\n"
    stacks = merge_stacks(containers, find_out, "/opt/stacks")
    demo = next(s for s in stacks if s.name == "demo")
    assert demo.compose_file == "/opt/stacks/demo/compose.yaml"
    assert demo.compose_dir == "/opt/stacks/demo"


def test_merge_stacks_conserve_plusieurs_fichiers_compose_du_label():
    containers = parse_docker_ps(
        '{"Names":"app","Image":"img:1","State":"running",'
        '"Labels":"com.docker.compose.project=demo,'
        'com.docker.compose.service=web,'
        'com.docker.compose.project.config_files=/srv/demo/compose.yaml,'
        '/srv/demo/compose.prod.yaml,'
        'com.docker.compose.project.working_dir=/srv/demo"}'
    )
    stack = merge_stacks(containers, "", "/opt/stacks")[0]
    assert stack.compose_file == "/srv/demo/compose.yaml,/srv/demo/compose.prod.yaml"
    cmd = build_compose_pull_cmd(stack.compose_file, stack.compose_dir, project_name=stack.name)
    assert "-f /srv/demo/compose.yaml -f /srv/demo/compose.prod.yaml" in cmd


# ------------------------------------------------------------ parse_index_digest
def test_parse_index_digest_ligne_simple():
    digest = parse_index_digest(_fixture("buildx_digest_nextcloud.txt"))
    assert digest == (
        "sha256:2222222222222222222222222222222222222222222222222222222222222222"
    )


def test_parse_index_digest_ignore_le_bruit_autour():
    sortie = (
        "WARNING: current commit information was not captured\n"
        "sha256:1111111111111111111111111111111111111111111111111111111111111111\n"
    )
    assert parse_index_digest(sortie) == (
        "sha256:1111111111111111111111111111111111111111111111111111111111111111"
    )


def test_parse_index_digest_invalide_ou_vide():
    assert parse_index_digest("") is None
    assert parse_index_digest("ERROR: no such image") is None
    assert parse_index_digest("sha256:") is None


# ------------------------------------------------------------- compare_digests
_LOCAL = "sha256:1111111111111111111111111111111111111111111111111111111111111111"
_REMOTE_DIFF = "sha256:2222222222222222222222222222222222222222222222222222222222222222"


def test_compare_digests_a_jour():
    assert compare_digests(f"nextcloud@{_LOCAL}", _LOCAL) == "a_jour"


def test_compare_digests_maj_dispo():
    assert compare_digests(f"nextcloud@{_LOCAL}", _REMOTE_DIFF) == "maj_dispo"


def test_compare_digests_inconnu():
    assert compare_digests("", _REMOTE_DIFF) == "inconnu"   # pas de digest local
    assert compare_digests(f"nextcloud@{_LOCAL}", "") == "inconnu"  # pas de distant


def test_compare_runtime_detecte_un_conteneur_non_recree():
    image_id = "sha256:" + "a" * 64
    ancien = "sha256:" + "b" * 64
    assert compare_runtime_image("a_jour", image_id, [image_id]) == "a_jour"
    assert compare_runtime_image("a_jour", image_id, [ancien]) == "recreation_requise"
    assert compare_runtime_image("a_jour", "", [ancien]) == "inconnu"
    assert compare_runtime_image("maj_dispo", image_id, [image_id]) == "maj_dispo"


# -------------------------------------------------------- fixtures cohérentes
def test_detection_bout_en_bout_sur_fixtures():
    # inspect (local) + digest d'index nextcloud (différent) → maj_dispo.
    _local_id, repo = parse_local_image_state(_fixture("inspect_digests.txt"))
    remote_nc = parse_index_digest(_fixture("buildx_digest_nextcloud.txt"))
    assert compare_digests(repo, remote_nc) == "maj_dispo"
    # inspect (local) + digest d'index générique (identique) → a_jour.
    remote_ok = parse_index_digest(_fixture("buildx_digest_generic.txt"))
    assert compare_digests(repo, remote_ok) == "a_jour"


def test_le_digest_par_plateforme_nest_pas_le_digest_dindex():
    """Régression du 27/07/2026 — le faux « MAJ dispo » universel.

    La brique 05 comparait les `RepoDigests` locaux (digest de l'INDEX) au
    `Descriptor.digest` d'une entrée de `docker manifest inspect --verbose`
    (digest du manifeste D'UNE PLATEFORME). Sur une image multi-architecture,
    ces deux valeurs diffèrent toujours : toutes les stacks étaient annoncées
    en retard, y compris celles mises à jour la veille. Ce test fige le fait
    qui rendait l'ancien algorithme faux, sur une sortie multi-arch réaliste.
    """
    local = _fixture("inspect_digests.txt").strip().split("@", 1)[1]
    entrees = json.loads(_fixture("manifest_verbose_multiarch.txt"))
    par_plateforme = [e["Descriptor"]["digest"] for e in entrees]

    assert len(par_plateforme) > 1                 # image multi-arch
    assert local not in par_plateforme             # ← l'ancien algo concluait « maj_dispo »
    for digest in par_plateforme:
        assert compare_digests(f"image@{local}", digest) == "maj_dispo"

    # Le digest d'index, lui, se compare : même image, aucune MAJ à faire.
    index = parse_index_digest(_fixture("buildx_digest_generic.txt"))
    assert compare_digests(f"image@{local}", index) == "a_jour"


# ------------------------------------------------------- stack_update_status
def test_stack_update_status():
    stack = StackInfo("demo", "f", "d", images=["a:1", "b:2"])
    assert stack_update_status(stack, {}) == "inconnu"
    assert stack_update_status(stack, {"a:1": "a_jour"}) == "a_jour"
    assert stack_update_status(stack, {"a:1": "a_jour", "b:2": "maj_dispo"}) == "maj_dispo"
    assert stack_update_status(
        stack, {("demo", "a:1"): "recreation_requise", ("demo", "b:2"): "a_jour"}
    ) == "recreation_requise"


def test_stack_update_status_non_suivi_gagne_sur_a_jour_mais_pas_sur_maj_dispo():
    # postgres:17-alpine (flottant, à jour) + listmonk:v6.2.0 (épinglé exact,
    # pas encore comparé à :latest) : la pire nouvelle honnête est « non
    # vérifié », pas "a_jour" (qui mentirait sur listmonk) ni "inconnu".
    stack = StackInfo(
        "listmonk", "f", "d", images=["postgres:17-alpine", "listmonk/listmonk:v6.2.0"]
    )
    assert stack_update_status(stack, {"postgres:17-alpine": "a_jour"}) == "epingle_non_verifie"
    # Mais une vraie MAJ disponible ailleurs reste prioritaire.
    assert stack_update_status(stack, {"postgres:17-alpine": "maj_dispo"}) == "maj_dispo"
    # Un tag qui n'est pas un numéro de version ne sera JAMAIS comparé :
    # « à vérifier soi-même », plus grave que « pas encore vérifié ».
    jeu = StackInfo("jeu", "f", "d", images=["itzg/minecraft-server:java25", "a/b:1.2.3"])
    assert stack_update_status(jeu, {}) == "non_suivi"


def test_latest_avec_variante_est_suivi():
    from core.updates import image_tag_suivi
    assert image_tag_suivi("vaultwarden/server:latest-alpine")
    assert not image_tag_suivi("vaultwarden/server:1.37.1-alpine")


def test_statuts_par_image_nomme_l_image_concernee():
    stack = StackInfo(
        "listmonk", "f", "d", images=["postgres:17-alpine", "listmonk/listmonk:v6.2.0"]
    )
    assert statuts_par_image(stack, {("listmonk", "postgres:17-alpine"): "maj_dispo"}) == [
        ("postgres:17-alpine", "maj_dispo"),
        ("listmonk/listmonk:v6.2.0", "epingle_non_verifie"),
    ]


def test_unique_images_ignore_les_digests_epingles():
    stacks = [
        StackInfo("a", "f", "d", images=["img:1", "shared:2"]),
        StackInfo("b", "f", "d", images=["shared:2", "pinned@sha256:abc"]),
    ]
    assert unique_images(stacks) == ["img:1", "shared:2"]


def test_unique_images_exclut_aussi_les_tags_non_suivis():
    # listmonk:v6.2.0 est un pin exact : interroger le registre pour lui ne
    # ferait que produire un "a_jour" indéfiniment faux (voir image_tag_suivi).
    stacks = [
        StackInfo(
            "listmonk", "f", "d",
            images=["postgres:17-alpine", "listmonk/listmonk:v6.2.0"],
        ),
    ]
    assert unique_images(stacks) == ["postgres:17-alpine"]


# ------------------------------------------------------------- image_tag_suivi
def test_image_tag_suivi_tags_flottants():
    for image in (
        "louislam/dockge:1",
        "jc21/nginx-proxy-manager:2",
        # Plus aucune image du catalogue n'utilise la forme `vN` depuis le
        # retrait de File Browser (brique 69) — le parseur doit continuer à la
        # gérer : un tag majeur peut porter le préfixe `v`.
        "exemple/appli:v2",
        "postgres:17-alpine",
        "mariadb:11",
        "redis:7-alpine",
        "redis:7.4-alpine",
        "mongo:8",
        "nextcloud:31-apache",
        "nicolargo/glances:latest",
    ):
        assert image_tag_suivi(image) is True, image


def test_image_tag_suivi_tags_exacts_non_suivis():
    for image in (
        "listmonk/listmonk:v6.2.0",
        "vaultwarden/server:1.37.1",
        "jellyfin/jellyfin:10.10.7",
        "ghcr.io/paperless-ngx/paperless-ngx:2.18.4",
        "authelia/authelia:4.39.20",
        "mumblevoip/mumble-server:v1.5.735-0",
        "ghcr.io/gethomepage/homepage:v1.5.0",
        "dpage/pgadmin4:9.17",       # majeur.mineur sans variante : ambigu → prudence
        "itzg/minecraft-server:java21",  # pas un numéro de version du tout
    ):
        assert image_tag_suivi(image) is False, image


# ----------------------------------------------------------- image_majeur_suivant
def test_image_majeur_suivant_incremente_le_tag():
    assert image_majeur_suivant("louislam/dockge:1") == "louislam/dockge:2"
    assert image_majeur_suivant("jc21/nginx-proxy-manager:2") == "jc21/nginx-proxy-manager:3"
    assert image_majeur_suivant("exemple/appli:v2") == "exemple/appli:v3"
    assert image_majeur_suivant("mariadb:11") == "mariadb:12"
    assert image_majeur_suivant("nextcloud:31-apache") == "nextcloud:32-apache"


def test_image_majeur_suivant_exclut_postgres():
    # 17-alpine est un choix délibéré (PGDATA), pas un retard : pas de sonde.
    assert image_majeur_suivant("postgres:17-alpine") is None
    assert image_majeur_suivant("postgres:16") is None


def test_image_majeur_suivant_none_si_non_sondable():
    # tag majeur.mineur + variante : incrémenter le majeur suppose un mineur
    # inventé, pas fiable.
    assert image_majeur_suivant("redis:7.4-alpine") is None
    # tag exact (non suivi) : pas de notion de "majeur suivant" fiable ici.
    assert image_majeur_suivant("listmonk/listmonk:v6.2.0") is None
    # latest : rien à incrémenter.
    assert image_majeur_suivant("nicolargo/glances:latest") is None


def test_image_tag_latest_cible():
    assert image_tag_latest_cible("listmonk/listmonk:v6.2.0") == "listmonk/listmonk:latest"
    assert image_tag_latest_cible("vaultwarden/server:1.37.1") == "vaultwarden/server:latest"
    assert image_tag_latest_cible("vaultwarden/server:1.37.1-alpine") == "vaultwarden/server:latest-alpine"
    assert image_tag_latest_cible("mumblevoip/mumble-server:v1.5.735-0") == "mumblevoip/mumble-server:latest"
    assert image_tag_latest_cible("dpage/pgadmin4:9.17") == "dpage/pgadmin4:latest"
    assert image_tag_latest_cible("itzg/minecraft-server:java21") is None
    assert image_tag_latest_cible("postgres:17-alpine") is None
    assert image_tag_latest_cible("nicolargo/glances:latest") is None
    assert image_tag_latest_cible("repo/img@sha256:abc") is None


def test_compare_pinned_with_latest_et_statut_stack():
    assert compare_pinned_with_latest(f"app@{_LOCAL}", _LOCAL) == "epingle_a_jour"
    # Un digest différent n'est pas une preuve : verdict en attente du numéro.
    assert compare_pinned_with_latest(f"app@{_LOCAL}", _REMOTE_DIFF) == "epingle_differe"
    assert compare_pinned_with_latest(f"app@{_LOCAL}", "") == "epingle_non_verifie"
    assert compare_pinned_with_latest("", _REMOTE_DIFF) == "epingle_non_verifie"

    stack = StackInfo(
        "listmonk", "f", "d", images=["postgres:17-alpine", "listmonk/listmonk:v6.2.0"]
    )
    assert stack_update_status(
        stack, {"postgres:17-alpine": "a_jour", "listmonk/listmonk:v6.2.0": "epingle_maj_dispo"}
    ) == "epingle_maj_dispo"
    assert stack_update_status(
        stack, {"postgres:17-alpine": "a_jour", "listmonk/listmonk:v6.2.0": "epingle_a_jour"}
    ) == "epingle_a_jour"
    assert unique_pinned_images([stack]) == [("listmonk/listmonk:v6.2.0", "listmonk/listmonk:latest")]


def test_parse_latest_version_et_cmd():
    cmd = build_latest_version_cmd("listmonk/listmonk:latest", "sha256:999")
    assert "gs-latest-version" in cmd
    assert "python3 -c" in cmd
    assert parse_latest_version("v6.3.0\n") == "v6.3.0"
    assert parse_latest_version("latest\n") == ""
    assert parse_latest_version("Traceback (most recent call last):\n") == ""
    assert parse_latest_version("") == ""


# ------------------------------------------------------- constructeurs compose
def test_build_compose_commands_quotent_les_chemins_avec_espaces():
    f = "/opt/mes stacks/demo/compose.yaml"
    d = "/opt/mes stacks/demo"
    pull = build_compose_pull_cmd(f, d)
    assert "'/opt/mes stacks/demo/compose.yaml'" in pull
    assert "--project-directory '/opt/mes stacks/demo'" in pull
    assert pull.endswith("pull --ignore-buildable")

    # shlex.quote ne met des guillemets que si nécessaire : « web » n'en a pas.
    up = build_compose_up_cmd(f, d, "web")
    assert up.endswith("up -d --no-deps --wait --wait-timeout 120 web")

    update = build_compose_update_cmd(f, d)
    assert " 2>&1 && " in update
    assert update.count("2>&1") == 2

    nomme = build_compose_update_cmd(f, d, project_name="prod_bleue")
    assert "docker compose --project-name prod_bleue" in nomme
    config = build_compose_config_cmd(f, d, "prod_bleue")
    assert config.endswith("config --format json")


def test_parse_compose_services_pour_une_stack_sans_conteneur():
    services, images = parse_compose_services(_fixture("compose_config_stopped.json"))
    assert services == ["vaultwarden"]
    assert images == ["vaultwarden/server:1.37.1"]
    assert parse_compose_services("sortie illisible") == ([], [])


def test_build_find_et_inspect_commands():
    find = build_find_stacks_cmd("/opt/stacks")
    assert find.startswith("find /opt/stacks -maxdepth 2")
    assert "-name 'compose.yaml'" in find
    assert r"\(" in find and r"\)" in find

    assert build_inspect_digests_cmd("nextcloud:29-apache") == (
        "docker image inspect --format '{{.Id}}|{{join .RepoDigests \";\"}}' "
        "nextcloud:29-apache"
    )
    batch_imgs = build_inspect_digests_batch_cmd(["nextcloud:29-apache", "repo/mon img:1"])
    assert batch_imgs.startswith("for img in nextcloud:29-apache 'repo/mon img:1'; do ")
    assert "docker image inspect --format '{{.Id}}|{{join .RepoDigests \";\"}}'" in batch_imgs
    assert "2>/dev/null || printf '\\n'" in batch_imgs

    assert build_runtime_image_ids_cmd(["app 1", "cron"]) == (
        "docker inspect --format '{{.Image}}' 'app 1' cron"
    )
    batch_rt = build_runtime_image_ids_batch_cmd(["app 1", "cron"])
    assert batch_rt == (
        "docker inspect --format '{{.Name}}|{{.Image}}' 'app 1' cron 2>/dev/null || true"
    )
    assert build_index_digest_cmd("nextcloud:29-apache") == (
        "docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "
        "nextcloud:29-apache"
    )


def test_build_batch_commands_refusent_les_listes_vides():
    for fn in (build_inspect_digests_batch_cmd, build_runtime_image_ids_batch_cmd):
        try:
            fn([])
        except ValueError:
            continue
        raise AssertionError(f"liste vide acceptée à tort : {fn.__name__}")


def test_parse_local_images_state_gere_presente_absente_et_bruit():
    img_id = "sha256:" + "a" * 64
    sortie = (
        f"nextcloud:29-apache|{img_id}|nextcloud@{_LOCAL}\n"
        "absente:1|\n"
        f"locale_sans_digest|{img_id}|\n"
        "\n"
        "ligne_sans_separateur\n"
    )
    assert parse_local_images_state(sortie) == {
        "nextcloud:29-apache": (img_id, f"nextcloud@{_LOCAL}"),
        "absente:1": ("", ""),
        "locale_sans_digest": (img_id, ""),
    }


def test_parse_runtime_image_ids_retire_le_slash_et_ignore_le_bruit():
    img_id = "sha256:" + "a" * 64
    ancien = "sha256:" + "b" * 64
    sortie = (
        f"/app|{img_id}\n"
        f"cron|{ancien}\n"
        "/sans_id|\n"
        "invalide\n"
    )
    assert parse_runtime_image_ids(sortie) == {
        "app": img_id,
        "cron": ancien,
    }


# ------------------------------------------------------------- plugin buildx
def test_sonde_et_policy_sont_des_lectures_sans_sudo():
    assert build_buildx_version_cmd() == "docker buildx version"
    policy = build_apt_policy_buildx_cmd()
    assert policy.startswith("LC_ALL=C apt-cache policy ")   # locale forcée
    assert "sudo" not in policy
    for paquet in PAQUETS_BUILDX:
        assert paquet in policy


def test_sonde_buildx_distingue_absence_et_panne_generique():
    assert buildx_est_absent("docker: 'buildx' is not a docker command.") is True
    assert buildx_est_absent("permission denied while connecting to Docker") is False
    assert buildx_est_absent("connexion SSH perdue") is False


def test_paquet_buildx_prefere_le_paquet_docker():
    # Les deux paquets sont disponibles : celui du dépôt officiel l'emporte,
    # c'est celui que le parcours « Docker & applis » installe déjà.
    assert paquet_buildx(_fixture("apt_policy_buildx.txt")) == "docker-buildx-plugin"


def test_paquet_buildx_retient_le_repli_ubuntu():
    sortie = (
        "docker-buildx-plugin:\n"
        "  Installed: (none)\n"
        "  Candidate: (none)\n"
        "  Version table:\n"
        "docker-buildx:\n"
        "  Installed: (none)\n"
        "  Candidate: 0.12.1+ds1-2ubuntu1\n"
        "  Version table:\n"
        "     0.12.1+ds1-2ubuntu1 500\n"
    )
    assert paquet_buildx(sortie) == "docker-buildx"


def test_paquet_buildx_aucun_candidat():
    # Rien d'installable → None, et la page dit pourquoi au lieu d'offrir un
    # bouton qui échouerait sur « Unable to locate package ».
    assert paquet_buildx("") is None
    assert paquet_buildx(
        "docker-buildx-plugin:\n  Installed: (none)\n  Candidate: (none)\n"
    ) is None


def test_toutes_les_commandes_ont_une_reponse_factice():
    """Chaîne complète en simulation : chaque commande a sa fixture (règle projet).

    Et le résultat est celui attendu de bout en bout — nextcloud en retard, le
    reste à jour — sans instancier le moindre widget.
    """
    from core.ssh import FakeSshService

    ssh = FakeSshService()
    for cmd in (build_buildx_version_cmd(),
                build_apt_policy_buildx_cmd(),
                build_install_buildx_cmd("docker-buildx-plugin"),
                build_compose_config_cmd(
                    "/opt/stacks/vaultwarden/compose.yaml",
                    "/opt/stacks/vaultwarden", "vaultwarden",
                ),
                build_inspect_digests_batch_cmd(["nextcloud:29-apache", "glances:latest"]),
                build_latest_version_cmd("listmonk/listmonk:latest", "sha256:999"),
                build_runtime_image_ids_cmd(["nextcloud-app-1"]),
                build_runtime_image_ids_batch_cmd(["nextcloud-app-1", "glance"]),
                build_compose_update_cmd(
                    "/opt/stacks/nextcloud/compose.yaml",
                    "/opt/stacks/nextcloud", project_name="nextcloud",
                )):
        assert ssh.run(cmd).exit_code == 0, cmd

    batch_local = ssh.run(
        build_inspect_digests_batch_cmd(["nextcloud:29-apache", "nicolargo/glances:latest"])
    )
    etats_locaux = parse_local_images_state(batch_local.stdout)
    assert "nextcloud:29-apache" in etats_locaux
    assert "nicolargo/glances:latest" in etats_locaux

    batch_rt = ssh.run(build_runtime_image_ids_batch_cmd(["nextcloud-app-1", "glances"]))
    ids_rt = parse_runtime_image_ids(batch_rt.stdout)
    assert ids_rt["nextcloud-app-1"] == etats_locaux["nextcloud:29-apache"][0]
    assert ids_rt["glances"] == etats_locaux["nicolargo/glances:latest"][0]

    for image, attendu in (("nextcloud:29-apache", "maj_dispo"), ("glances:latest", "a_jour")):
        local = ssh.run(build_inspect_digests_cmd(image))
        distant = ssh.run(build_index_digest_cmd(image))
        assert local.exit_code == 0 and distant.exit_code == 0
        _local_id, repo_digests = parse_local_image_state(local.stdout)
        statut = compare_digests(repo_digests,
                                 parse_index_digest(distant.stdout) or "")
        assert statut == attendu, image


def test_build_install_buildx_refuse_un_paquet_inattendu():
    """Le nom vient d'une sortie serveur : il ne rentre pas librement dans sudo."""
    assert build_install_buildx_cmd("docker-buildx-plugin") == (
        "sudo apt-get install -y docker-buildx-plugin"
    )
    for douteux in ("docker-buildx-plugin; rm -r /", "curl", ""):
        try:
            build_install_buildx_cmd(douteux)
        except ValueError:
            continue
        raise AssertionError(f"paquet accepté à tort : {douteux!r}")


# ------------------------------------------------ cycle de vie de la page Qt
class _WidgetMuet:
    def __init__(self):
        self.texte = ""

    def setText(self, texte):
        self.texte = texte

    def __getattr__(self, _nom):
        return lambda *_args, **_kwargs: None


def test_page_ignore_un_retour_apt_dune_ancienne_session():
    from modules.updates import UpdatesPage

    page = SimpleNamespace(_session_generation=8, _apt_etat="serveur courant")
    resultat = SimpleNamespace(exit_code=0, stdout="")

    UpdatesPage._on_apt_etat(page, resultat, generation=7)

    assert page._apt_etat == "serveur courant"


def test_deconnexion_efface_les_donnees_du_serveur_precedent():
    from core import apt, fwupd
    from modules.updates import UpdatesPage

    widget = _WidgetMuet
    coupes = []
    page = SimpleNamespace(
        _session_generation=4,
        _check_generation=1,
        _inventory_generation=1,
        _docker_operation_generation=1,
        _digest_cache={"image": "a_jour"},
        _digest_cache_majeure={"image": True},
        _pinned_latest_version={"image": "v2.0.0"},
        _containers=["ancien conteneur"],
        _stacks=["ancienne stack"],
        _inventory_enrich_queue=["ancienne stack"],
        _buildx_paquet="docker-buildx-plugin",
        _buildx_label=widget(),
        _buildx_btn=widget(),
        _handle=None,
        _busy=True,
        _console=widget(),
        _apt_handle=None,
        _apt_busy=True,
        _apt_etat=apt.EtatApt(total=5),
        _apt_paquets=["ancien paquet"],
        _apt_reparation_necessaire=True,
        _apt_audit_a_relancer=True,
        _sys_console=widget(),
        _sys_tree=widget(),
        _sys_resume=widget(),
        _sys_index=widget(),
        _sys_bandeau=widget(),
        _fwupd_handle=None,
        _fwupd_busy=True,
        _fwupd_etat=fwupd.EtatFwupd(lecture_valide=True),
        _fw_console=widget(),
        _fw_tree=widget(),
        _fw_resume=widget(),
        _fw_meta=widget(),
        _fw_bandeau=widget(),
        _compter_onglet=lambda _nom, _nombre: None,
        _lastcheck_label=widget(),
        _dockge_btn=widget(),
        _rebuild_tree=lambda: None,
        _update_summary=lambda: None,
        _set_controls_enabled=lambda _enabled: None,
        _apt_set_controls_enabled=lambda _enabled: None,
        _fwupd_set_controls_enabled=lambda _enabled: None,
        _version_coupee=lambda: coupes.append(True),
    )

    UpdatesPage._on_ssh_state(page, "déconnecté")
    assert coupes == [True]   # un passage de version en cours est signalé


    assert page._session_generation == 5
    assert page._containers == [] and page._stacks == []
    assert page._pinned_latest_version == {}
    assert page._apt_paquets == [] and page._apt_etat == apt.EtatApt()
    assert page._fwupd_etat == fwupd.EtatFwupd()
    assert page._busy is page._apt_busy is page._fwupd_busy is False


def test_page_nannonce_pas_fwupd_a_jour_si_la_lecture_est_invalide():
    from modules.updates import UpdatesPage

    resume = _WidgetMuet()
    meta = _WidgetMuet()
    page = SimpleNamespace(
        _session_generation=3,
        _fwupd_etat=None,
        _fwupd_busy=False,
        _fw_resume=resume,
        _fw_meta=meta,
        _fw_bandeau=_WidgetMuet(),
        _compter_onglet=lambda _nom, _nombre: None,
        _fwupd_remplir_liste=lambda _etat: None,
        _fwupd_set_controls_enabled=lambda _enabled: None,
    )
    resultat = SimpleNamespace(exit_code=0, stdout="@@UPGRADES\n{json tronque")

    UpdatesPage._on_fwupd_etat(page, resultat, generation=3)

    assert "impossible" in resume.texte.lower()
    assert "aucun verdict" in meta.texte.lower()


def test_verrou_global_couvre_docker_apt_et_fwupd():
    from modules.updates import UpdatesPage

    for etats in (
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ):
        page = SimpleNamespace(
            _busy=etats[0], _apt_busy=etats[1], _fwupd_busy=etats[2]
        )
        assert UpdatesPage._operation_active(page) is True

    page = SimpleNamespace(_busy=False, _apt_busy=False, _fwupd_busy=False)
    assert UpdatesPage._operation_active(page) is False


def test_campagne_updates_groupe_inspect_local_et_runtime():
    from modules.updates import UpdatesPage

    appels: list[str] = []

    class _SshCapture:
        def run_async(self, cmd, callback):
            appels.append(cmd)
            if "docker image inspect --format" in cmd:
                sortie = (
                    "img-ok:1|sha256:aaa|repo@sha256:111\n"
                    "img-old:1|sha256:bbb|repo@sha256:222\n"
                )
            elif "docker buildx imagetools inspect" in cmd:
                sortie = "sha256:111\n" if "img-ok:1" in cmd else "sha256:999\n"
            elif "docker inspect --format" in cmd:
                sortie = "/ok-app|sha256:aaa\n/stale-app|sha256:000\n"
            else:
                raise AssertionError(f"commande inattendue : {cmd}")
            callback(SimpleNamespace(exit_code=0, stdout=sortie, stderr=""))

    st_ok = StackInfo("ok", "f", "d", images=["img-ok:1"])
    st_stale = StackInfo("stale", "f", "d", images=["img-ok:1"])
    st_old = StackInfo("old", "f", "d", images=["img-old:1"])

    page = SimpleNamespace(
        _ssh=_SshCapture(),
        _stacks=[st_ok, st_stale, st_old],
        _check_generation=1,
        _check_queue=["img-ok:1", "img-old:1"],
        _check_i=0,
        _check_done=0,
        _check_in_flight=0,
        _check_cache_temp={},
        _registry_cache_temp={},
        _local_images_temp={},
        _runtime_queue=[
            (st_ok, "img-ok:1", ["ok-app"]),
            (st_stale, "img-ok:1", ["stale-app"]),
            (st_old, "img-old:1", ["old-app"]),
        ],
        _check_queue_majeure=[],
        _check_i_majeure=0,
        _check_done_majeure=0,
        _check_in_flight_majeure=0,
        _check_queue_epingles=[],
        _check_i_epingles=0,
        _check_done_epingles=0,
        _check_in_flight_epingles=0,
        _pinned_cache_temp={},
        _pinned_latest_version={},
        _digest_cache={},
        _digest_cache_majeure={},
        _busy=True,
        _buildx_label=_WidgetMuet(),
        _buildx_btn=_WidgetMuet(),
        _lastcheck_label=_WidgetMuet(),
        _set_controls_enabled=lambda _e: None,
        _apt_set_controls_enabled=lambda _e: None,
        _fwupd_set_controls_enabled=lambda _e: None,
        _rebuild_tree=lambda: None,
        _evenement=lambda *_a, **_kw: None,
    )
    # Câbler les méthodes de UpdatesPage sur l'objet simulé.
    for nom in (
        "_on_inspect_batch",
        "_check_next",
        "_on_manifest",
        "_finish_check",
        "_on_runtime_batch",
        "_apply_runtime_results",
        "_check_majeure_next",
        "_check_epingles_next",
        "_on_epingle_probe",
        "_on_epingle_version",
        "_finish_all",
    ):
        setattr(page, nom, getattr(UpdatesPage, nom).__get__(page, UpdatesPage))

    UpdatesPage._on_buildx_probe(
        page, SimpleNamespace(exit_code=0, stdout="", stderr=""), generation=1
    )

    # Exactement : 1 inspect local groupé + 2 imagetools + 1 inspect runtime groupé.
    assert len(appels) == 4
    assert appels[0].startswith("for img in img-ok:1 img-old:1; do ")
    assert appels[1].startswith("docker buildx imagetools inspect")
    assert appels[2].startswith("docker buildx imagetools inspect")
    assert appels[3].startswith("docker inspect --format '{{.Name}}|{{.Image}}' ok-app stale-app ")
    assert "old-app" not in appels[3]  # déjà maj_dispo → inutile d'inspecter le runtime

    assert page._digest_cache == {
        ("ok", "img-ok:1"): "a_jour",
        ("stale", "img-ok:1"): "recreation_requise",
        ("old", "img-old:1"): "maj_dispo",
    }
    assert page._busy is False


def test_campagne_updates_parallelise_avec_plafond_et_ordre_arbitraire():
    from modules.updates import UpdatesPage, _MAX_CONCURRENT_CHECKS

    en_attente: list[tuple[str, object]] = []
    max_en_vol = 0
    fin_appels = 0

    class _SshDiffere:
        def run_async(self, cmd, callback):
            nonlocal max_en_vol
            en_attente.append((cmd, callback))
            max_en_vol = max(max_en_vol, len(en_attente))

    def _terminer(index: int, stdout: str = "sha256:111\n"):
        _cmd, cb = en_attente.pop(index)
        cb(SimpleNamespace(exit_code=0, stdout=stdout, stderr=""))

    def _finish_all(_gen):
        nonlocal fin_appels
        fin_appels += 1

    images = [f"app{i}:1" for i in range(6)]
    page = SimpleNamespace(
        _ssh=_SshDiffere(),
        _check_generation=5,
        _check_queue=images,
        _check_i=0,
        _check_done=0,
        _check_in_flight=0,
        _check_cache_temp={},
        _registry_cache_temp={},
        _local_images_temp={img: ("sha256:aaa", "repo@sha256:111") for img in images},
        _runtime_queue=[(StackInfo(f"s{i}", "f", "d"), f"app{i}:1", []) for i in range(6)],
        _check_queue_majeure=[(f"app{i}:1", f"app{i}:2") for i in range(5)],
        _check_i_majeure=0,
        _check_done_majeure=0,
        _check_in_flight_majeure=0,
        _check_queue_epingles=[],
        _check_i_epingles=0,
        _check_done_epingles=0,
        _check_in_flight_epingles=0,
        _pinned_cache_temp={},
        _pinned_latest_version={},
        _digest_cache_majeure={},
        _lastcheck_label=_WidgetMuet(),
        _finish_all=_finish_all,
    )
    for nom in (
        "_check_next",
        "_on_manifest",
        "_finish_check",
        "_apply_runtime_results",
        "_check_majeure_next",
        "_on_majeure_probe",
        "_check_epingles_next",
        "_on_epingle_probe",
        "_on_epingle_version",
    ):
        setattr(page, nom, getattr(UpdatesPage, nom).__get__(page, UpdatesPage))

    page._check_next(5)
    # 4 requêtes immédiatement en vol (plafond respecté), jamais 6.
    assert len(en_attente) == _MAX_CONCURRENT_CHECKS
    assert max_en_vol == _MAX_CONCURRENT_CHECKS

    # Retours dans le désordre jusqu'à la fin de la passe registre.
    _terminer(2)
    assert len(en_attente) == _MAX_CONCURRENT_CHECKS  # app4:1 est lancée
    _terminer(0)
    assert len(en_attente) == _MAX_CONCURRENT_CHECKS  # app5:1 est lancée
    assert page._check_i == 6
    assert page._check_done == 2
    assert fin_appels == 0

    while page._check_in_flight > 0:
        _terminer(-1)

    # Passe registre finie → aucune cible runtime → passe majeur lancée (4 en vol).
    assert page._check_done == 6
    assert all(page._check_cache_temp[(f"s{i}", f"app{i}:1")] == "a_jour" for i in range(6))
    assert len(en_attente) == _MAX_CONCURRENT_CHECKS
    assert fin_appels == 0

    while en_attente:
        _terminer(0, "sha256:222\n")

    assert fin_appels == 1
    assert max_en_vol == _MAX_CONCURRENT_CHECKS
    assert all(page._digest_cache_majeure[f"app{i}:1"] is True for i in range(5))


def test_campagne_updates_detecte_epingle_pas_a_la_derniere_version():
    from modules.updates import UpdatesPage

    class _SshEpingle:
        def run_async(self, cmd, callback):
            if "docker image inspect --format" in cmd:
                sortie = "listmonk/listmonk:v6.2.0|sha256:aaa|listmonk/listmonk@sha256:111\n"
            elif "docker buildx imagetools inspect" in cmd and "listmonk/listmonk:latest" in cmd:
                sortie = "sha256:999\n"
            elif "gs-latest-version" in cmd:
                sortie = "v6.3.0\n"
            else:
                raise AssertionError(f"commande inattendue : {cmd}")
            callback(SimpleNamespace(exit_code=0, stdout=sortie, stderr=""))

    st = StackInfo("listmonk", "f", "d", images=["listmonk/listmonk:v6.2.0"])
    page = SimpleNamespace(
        _ssh=_SshEpingle(),
        _stacks=[st],
        _check_generation=1,
        _check_queue=[],
        _check_i=0,
        _check_done=0,
        _check_in_flight=0,
        _check_cache_temp={},
        _registry_cache_temp={},
        _local_images_temp={},
        _runtime_queue=[],
        _check_queue_majeure=[],
        _check_i_majeure=0,
        _check_done_majeure=0,
        _check_in_flight_majeure=0,
        _check_queue_epingles=[("listmonk/listmonk:v6.2.0", "listmonk/listmonk:latest")],
        _check_i_epingles=0,
        _check_done_epingles=0,
        _check_in_flight_epingles=0,
        _pinned_cache_temp={},
        _pinned_latest_version={},
        _version_par_digest={},
        _digest_cache={},
        _digest_cache_majeure={},
        _busy=True,
        _buildx_label=_WidgetMuet(),
        _buildx_btn=_WidgetMuet(),
        _lastcheck_label=_WidgetMuet(),
        _set_controls_enabled=lambda _e: None,
        _apt_set_controls_enabled=lambda _e: None,
        _fwupd_set_controls_enabled=lambda _e: None,
        _rebuild_tree=lambda: None,
        _evenement=lambda *_a, **_kw: None,
    )
    for nom in (
        "_on_inspect_batch",
        "_check_next",
        "_finish_check",
        "_apply_runtime_results",
        "_check_majeure_next",
        "_check_epingles_next",
        "_on_epingle_probe",
        "_on_epingle_version",
        "_conclure_epingle",
        "_finish_all",
    ):
        setattr(page, nom, getattr(UpdatesPage, nom).__get__(page, UpdatesPage))

    UpdatesPage._on_buildx_probe(
        page, SimpleNamespace(exit_code=0, stdout="", stderr=""), generation=1
    )

    assert page._digest_cache == {("listmonk", "listmonk/listmonk:v6.2.0"): "epingle_maj_dispo"}
    assert page._pinned_latest_version == {"listmonk/listmonk:v6.2.0": "v6.3.0"}
    assert stack_update_status(st, page._digest_cache) == "epingle_maj_dispo"
    assert page._busy is False
    assert page._version_par_digest == {"sha256:999": "v6.3.0"}

    # Deuxième campagne : le numéro du même digest est déjà connu, il n'est
    # pas relu (chaque lecture peut coûter des téléchargements Docker Hub).
    appels = []
    lancer = page._ssh.run_async

    def compter(cmd, callback):
        appels.append(cmd)
        lancer(cmd, callback)

    page._ssh = SimpleNamespace(run_async=compter)
    page._check_generation = 2
    page._check_i_epingles = page._check_done_epingles = 0
    page._pinned_cache_temp = {}
    page._check_cache_temp = {}
    page._pinned_latest_version = {}
    page._busy = True
    UpdatesPage._on_buildx_probe(
        page, SimpleNamespace(exit_code=0, stdout="", stderr=""), generation=2
    )
    assert not any("gs-latest-version" in c for c in appels)
    assert page._digest_cache == {("listmonk", "listmonk/listmonk:v6.2.0"): "epingle_maj_dispo"}


def test_numeros_version():
    from core.updates import numeros_version
    assert numeros_version("v1.34.2-alpine") == (1, 34, 2)
    assert numeros_version("v1.5.939-0") == (1, 5, 939)
    assert numeros_version("5.0.0.1") == (5, 0, 0, 1)
    assert numeros_version("nightly") is None
    assert numeros_version("2024abc") is None


def test_verdict_version_epinglee_n_accuse_que_sur_preuve():
    from core.updates import verdict_version_epinglee as v
    # Plus récent, même majeure.
    assert v("listmonk/listmonk:v6.2.0", "v6.3.0") == "epingle_maj_dispo"
    assert v("a:v1.5.939-0", "v1.5.940-0") == "epingle_maj_dispo"
    # Nouvelle majeure (en 0.x, c'est le deuxième numéro).
    assert v("a:1.2.3", "v2.0.0") == "epingle_majeure_dispo"
    assert v("a:0.22.3", "0.23.0") == "epingle_majeure_dispo"
    assert v("a:0.22.3", "0.22.4") == "epingle_maj_dispo"
    # Même version : image republiée, pas d'accusation.
    assert v("a:6.2.0", "v6.2.0") == "epingle_republiee"
    # Tag de série (v3.8) : latest porte un correctif de cette série.
    assert v("traefik:v3.8", "v3.8.2") == "epingle_correctif_dispo"
    assert v("traefik:v3.8", "v3.8.0") == "epingle_republiee"
    # latest plus ancien que l'épinglé (préversion épinglée, latest en retard).
    assert v("a:6.2.0", "5.9") == "epingle_a_jour"
    # Numéro moins précis que l'épinglé, même série : on ne sait pas.
    assert v("traefik:v3.8.1", "v3.8") == "epingle_latest_differe"
    assert v("traefik:v3.8.1", "v3.9") == "epingle_maj_dispo"
    # Illisible : on ne conclut pas.
    assert v("a:1.2", "nightly") == "epingle_latest_differe"
    assert v("a:1.2", "") == "epingle_latest_differe"


def test_stack_update_status_informations_epinglees_sans_accuser():
    stack = StackInfo("s", "f", "d", images=["postgres:17-alpine", "a/b:1.2.3"])
    base = {"postgres:17-alpine": "a_jour"}
    assert stack_update_status(stack, {**base, "a/b:1.2.3": "epingle_republiee"}) == "epingle_a_jour"
    assert stack_update_status(stack, {**base, "a/b:1.2.3": "epingle_majeure_dispo"}) == (
        "epingle_majeure_dispo"
    )
    assert stack_update_status(stack, {**base, "a/b:1.2.3": "epingle_correctif_dispo"}) == (
        "epingle_correctif_dispo"
    )
    assert stack_update_status(StackInfo("t", "f", "d", images=["postgres:17-alpine"]), base) == "a_jour"


def test_script_version_etiquettes_hub_avant_manifestes_et_realm_https():
    from core.updates import _SCRIPT_LATEST_VERSION as script
    compile(script, "gs-latest-version", "exec")
    # L'API des étiquettes de Docker Hub ne compte pas dans le quota : elle
    # passe en premier, les GET de manifeste (comptés) en repli.
    assert "essais.insert(0, par_etiquettes_hub)" in script
    assert 'realm.startswith("https://")' in script


def test_raison_echec_latest_distingue_les_causes():
    from core.updates import raison_echec_latest
    assert raison_echec_latest(
        "ERROR: docker.io/mumblevoip/mumble-server:latest: not found"
    ) == "epingle_sans_latest"
    assert raison_echec_latest("manifest unknown: manifest unknown") == "epingle_sans_latest"
    assert raison_echec_latest(
        "toomanyrequests: You have reached your unauthenticated pull rate limit"
    ) == "epingle_quota"
    assert raison_echec_latest("dial tcp: lookup registry-1.docker.io: no such host") == (
        "epingle_echec"
    )
    assert raison_echec_latest("") == "epingle_echec"


def test_stack_update_status_causes_de_non_verification():
    stack = StackInfo("s", "f", "d", images=["postgres:17-alpine", "a/b:1.2.3"])
    base = {"postgres:17-alpine": "a_jour"}
    for statut in ("epingle_sans_latest", "epingle_quota", "epingle_echec",
                   "epingle_absent_local"):
        assert stack_update_status(stack, {**base, "a/b:1.2.3": statut}) == statut
    # « Pas de latest » (jamais comparable) passe avant « registre injoignable ».
    deux = StackInfo("s", "f", "d", images=["a/b:1.2.3", "c/d:4.5.6"])
    assert stack_update_status(
        deux, {"a/b:1.2.3": "epingle_echec", "c/d:4.5.6": "epingle_sans_latest"}
    ) == "epingle_sans_latest"


def test_onglets_systeme_en_premier():
    """Demande du 29/12/2026 : la mise à jour du système est la plus fréquente."""
    from modules.updates import _ONGLETS

    assert [nom for nom, _titre in _ONGLETS] == ["systeme", "docker", "firmware"]


def test_selecteur_refuse_un_onglet_masque():
    """APT éteint : ni le sélecteur ni la liste déroulante ne rouvrent son onglet."""
    from modules.updates import UpdatesPage

    ouverts = []
    remis = []
    tabs = SimpleNamespace(
        count=lambda: 3,
        isTabVisible=lambda i: i != 0,
        setCurrentIndex=ouverts.append,
        currentIndex=lambda: 1,
    )
    page = SimpleNamespace(
        _tabs=tabs,
        _onglets_switch=SimpleNamespace(set_index=remis.append),
        _onglets_combo=SimpleNamespace(setCurrentIndex=remis.append),
    )
    UpdatesPage._choisir_onglet(page, 0)
    assert ouverts == [] and remis == [1, 1]
    UpdatesPage._choisir_onglet(page, 2)
    assert ouverts == [2]


def test_logiciels_d_une_application_bases_en_dernier():
    from core.updates import StackContainer, StackInfo, logiciels_stack

    stack = StackInfo(
        "cloud", "c.yaml", "/x", services=["db", "app", "redis"],
        containers=[
            StackContainer("db1", "db", "docker.io/library/Postgres:16-alpine", "running"),
            StackContainer("app1", "app", "nextcloud:34", "exited"),
        ],
        images_services={"redis": "redis:7"},
    )
    lus = logiciels_stack(stack)
    assert [(l.service, l.role, l.running) for l in lus] == [
        ("app", "", False), ("db", "base de données", True), ("redis", "cache", False),
    ]
    assert lus[2].image == "redis:7"


def test_images_par_service_d_une_stack_arretee():
    from core.updates import parse_compose_images_par_service

    sortie = '{"services": {"app": {"image": "a:1"}, "cron": {"image": "a:1"}, "x": {}}}'
    assert parse_compose_images_par_service(sortie) == {"app": "a:1", "cron": "a:1"}
    assert parse_compose_images_par_service("pas du json") == {}


def test_base_sans_numero_de_version():
    from core.updates import base_a_tag_flottant, role_logiciel

    for image in ("postgres:latest", "mariadb:lts", "postgres", "bitnami/postgresql:latest",
                  "registre:5000/pgvector/pgvector"):
        assert base_a_tag_flottant(image), image
    for image in ("postgres:16-alpine", "mariadb:11", "redis:latest", "nextcloud:latest",
                  "postgres@sha256:abc"):
        assert not base_a_tag_flottant(image), image
    assert role_logiciel("db", "percona/percona-server:8.0") == "base de données"
