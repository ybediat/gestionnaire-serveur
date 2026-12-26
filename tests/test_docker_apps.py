"""tests/test_docker_apps.py — invariants du parcours « Docker + applis » (brique 14).

Tests de DONNÉES (aucun Qt). Les garde-fous globaux de la brique 12 (un seul sudo
par commande, aucune commande interdite, complétude fake) couvrent déjà ce parcours
via `tests/test_parcours.py`. Ici on verrouille ce qui est propre à la 14 :
épinglage des images, cohérence ports publiés / pare-feu, secrets générés, ordre
des commandes — et la **non-régression des fixtures de la brique 05**, dont l'ordre
dans `FIXTURES` est le point piégeux de cette brique.
"""
from __future__ import annotations

import re

from core.backup_sources import valider as valider_sources
from core.fake_fixtures import FIXTURES
from core.parcours import charger_parcours, substituer_jetons
from core.reseaux import NOMS_FAMILLES
from core.ssh import FakeSshService
from core.updates import build_compose_pull_cmd, build_compose_up_cmd
from parcours.docker_apps import (
    SPEC_BACKUP_DOCKGE,
    SPEC_BACKUP_SFTPGO,
    SPEC_BACKUP_UPTIME_KUMA,
)

_charge = charger_parcours("docker_apps")
assert _charge is not None, "le parcours docker_apps doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_JETONS = {
    "__USER__": "yannis",
    "__HOST__": "192.168.1.50",
    "__STACKS_DIR__": "/opt/stacks",
    "__BACKUP_DIR__": "/srv/backups",
    "__SFTPGO_DATA_DIR__": "/mnt/sftpgo",
    "__ALEA__": "deadbeefdeadbeef",
}


def test_sftpgo_monte_les_fichiers_hors_stack_et_garde_sa_config_dans_stack():
    compose = "\n".join(_heredocs(_ETAPES["sftpgo"]))
    rendu = substituer_jetons(compose, _JETONS)
    assert "/mnt/sftpgo:/srv/sftpgo" in rendu
    assert "./config:/var/lib/sftpgo" in rendu
    assert "./donnees:/srv/sftpgo" not in rendu


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


def _heredocs(etape) -> list[str]:
    """Contenu des composes écrits par heredoc dans une étape."""
    return [s for s in _shells(etape) if "cat > " in s and "EOF" in s]


def _index_dans(commandes, motif) -> int:
    for i, shell in enumerate(commandes):
        if re.search(motif, shell):
            return i
    return -1


_TOUS_HEREDOCS = [h for e in PARCOURS.etapes for h in _heredocs(e)]


# ============================================================================
#                       STRUCTURE ET DÉPENDANCES
# ============================================================================
def test_les_etapes_attendues():
    attendues = [
        "installer_docker", "docker_maj_auto", "groupe_docker", "reconnecter_appli",
        "rotation_logs",
        "dossier_stacks",
        "reseaux_familles", "dockge", "dockge_securiser", "dockge_backup",
        "dockge_confine", "glances",
        "glances_historique_serveur", "uptime_kuma",
        "kuma_securiser", "uptime_kuma_backup", "sftpgo", "sftpgo_backup",
        "autokuma", "autokuma_identifiants", "autokuma_relancer",
        "generer_moniteurs_kuma", "bilan",
    ]
    assert [e.etape_id for e in PARCOURS.etapes] == attendues


def test_dependances_requiert():
    assert set(_ETAPES["reseaux_familles"].requiert) == {"installer_docker", "dossier_stacks"}
    # Dockge n'entre dans aucune famille : il ne dépend pas de leur création.
    assert set(_ETAPES["dockge"].requiert) == {"installer_docker", "dossier_stacks"}
    assert _ETAPES["dockge_confine"].requiert == ("dockge",)
    # Applications du socle : dépendent seulement de Dockge.
    for eid in ("glances", "uptime_kuma", "sftpgo"):
        assert _ETAPES[eid].requiert == ("dockge",), eid
    assert _ETAPES["groupe_docker"].requiert == ("installer_docker",)
    # Gates de sécurisation (compte admin / identifiants par défaut) : chacune
    # requiert seulement le déploiement de son appli.
    assert _ETAPES["dockge_securiser"].requiert == ("dockge",)
    assert _ETAPES["kuma_securiser"].requiert == ("uptime_kuma",)


def test_applis_facultatives_sont_optionnelles():
    assert _ETAPES["sftpgo"].optionnelle is True


def test_la_publication_a_demenage_dans_le_parcours_d_acces():
    """Depuis le 12/10/2026, ce parcours s'arrête au socle : NPM, Pangolin et le
    choix de publication vivent dans « Accéder à ses services »."""
    for eid in ("choisir_publication", "npm", "npm_securiser", "reseau_interne",
                "pangolin", "pangolin_init", "pangolin_brancher"):
        assert eid not in _ETAPES, eid
    assert "fiche:acces_services" in _ETAPES["bilan"].explication


def test_groupe_docker_nest_pas_optionnelle():
    """Ses commandes utilisent `sudo docker` donc ce parcours n'en dépend pas,
    mais le reste de l'appli (Tableau de bord, Logs, Santé) lit Docker sans
    sudo en tâche de fond : sans ce groupe elle reste en `permission denied`.
    L'étape doit donc apparaître comme requise, pas comme « Passer »-able."""
    assert _ETAPES["groupe_docker"].optionnelle is False
    # Étape « Dockge confiné » : une vérification pédagogique, sans écriture.
    assert _ETAPES["dockge_confine"].type == "manuelle"
    assert _ETAPES["dockge_confine"].commandes == ()
    assert "docker port dockge 5001/tcp" in _ETAPES["dockge_confine"].check


# ============================================================================
#   REVUE SÉCURITÉ DU 10/11/2026 : PORTS CONFINÉS, CORRECTIFS DOCKER, SFTP
# ============================================================================
def _executer_sh(script: str, env_path: str) -> int:
    import os
    import subprocess

    env = dict(os.environ, PATH=f"{env_path}:{os.environ.get('PATH', '')}")
    return subprocess.run(["sh", "-c", script], env=env).returncode


def _faux_docker(dossier, sortie_port: str, en_marche: bool = True) -> None:
    """Faux `docker` : `docker port …` répond `sortie_port`, `docker inspect`
    répond l'état « en marche »."""
    import os

    (dossier / "port.txt").write_text(sortie_port)
    (dossier / "docker").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = port ]; then cat {dossier}/port.txt; exit 0; fi\n'
        f'if [ "$1" = inspect ]; then echo {"true" if en_marche else "false"}; exit 0; fi\n'
        "exit 1\n"
    )
    os.chmod(dossier / "docker", 0o755)


def test_confinement_refuse_une_seconde_publication_sur_toutes_les_adresses(tmp_path):
    """L'ancien `grep -q '^127.0.0.1:'` passait si le port était publié À LA
    FOIS sur 127.0.0.1 et sur 0.0.0.0. Toutes les lignes doivent être locales."""
    import shutil

    import pytest

    from core.parcours import port_publie_en_local

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents (Windows)")
    cmd = port_publie_en_local("dockge", 5001)
    cas = {
        "127.0.0.1:5001\n": 0,
        "127.0.0.1:5001\n[::1]:5001\n": 0,
        "127.0.0.1:5001\n0.0.0.0:5001\n": 1,
        "0.0.0.0:5001\n[::]:5001\n": 1,
        "192.168.1.50:5001\n": 1,
        "": 1,   # port non publié : l'appli ne pourrait pas l'ouvrir non plus
    }
    for sortie, attendu in cas.items():
        _faux_docker(tmp_path, sortie)
        assert _executer_sh(cmd, str(tmp_path)) == attendu, repr(sortie)


def test_glances_kuma_sftpgo_verifient_leur_confinement():
    """Leur compose n'est jamais réécrit s'il existe : un port ouvert à la
    main restait au vert. Check ET vérification contrôlent désormais le port."""
    for eid, conteneur, port in (
        ("glances", "glances", 61208),
        ("uptime_kuma", "uptime-kuma", 3001),
        ("sftpgo", "sftpgo", 8080),
    ):
        etape = _ETAPES[eid]
        attendu = f"docker port {conteneur} {port}/tcp"
        assert attendu in etape.check, eid
        assert attendu in etape.verification, eid
        assert etape.check.count("sudo") == 1, eid
        assert etape.verification.count("sudo") == 1, eid


def test_check_confine_tourne_en_vrai(tmp_path):
    """`stack_en_marche_confinee` exécuté avec un faux docker et un faux sudo."""
    import os
    import shutil

    import pytest

    from core.parcours import stack_en_marche_confinee

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents (Windows)")
    (tmp_path / "sudo").write_text('#!/bin/sh\nexec "$@"\n')
    os.chmod(tmp_path / "sudo", 0o755)
    (tmp_path / "glances").mkdir()
    (tmp_path / "glances" / "compose.yaml").write_text("services: {}\n")
    cmd = stack_en_marche_confinee("glances", "glances", 61208).replace(
        "__STACKS_DIR__", str(tmp_path))
    _faux_docker(tmp_path, "127.0.0.1:61208\n")
    assert _executer_sh(cmd, str(tmp_path)) == 0
    _faux_docker(tmp_path, "0.0.0.0:61208\n[::]:61208\n")
    assert _executer_sh(cmd, str(tmp_path)) == 1
    _faux_docker(tmp_path, "127.0.0.1:61208\n", en_marche=False)
    assert _executer_sh(cmd, str(tmp_path)) == 1


def test_verification_http_et_check_ne_sort_pas_avant_le_check():
    """`_verif_http` finit par `exit` : sans sous-commande, la suite serait ignorée."""
    from parcours.docker_apps import _verif_http_et_check

    verif = _verif_http_et_check(61208, "false")
    assert verif.startswith("(for ") and verif.endswith(") && false")


def test_correctifs_docker_dans_les_mises_a_jour_automatiques():
    """Revue du 10/11/2026 : unattended-upgrades ne suit que les dépôts d'Ubuntu.
    Le dépôt Docker y est ajouté par un fichier à part, et plus aucun texte ne
    promet que ses mises à jour « arrivent avec celles d'Ubuntu » sans lui."""
    etape = _ETAPES["docker_maj_auto"]
    assert etape.requiert == ("installer_docker",)
    assert etape.optionnelle is False
    commande = etape.commandes[0]
    assert commande.fichier == "/etc/apt/apt.conf.d/51gestionnaire-docker"
    assert "Unattended-Upgrade::Origins-Pattern" in commande.contenu_fichier
    assert '"origin=Docker,label=Docker CE,archive=${distro_codename}";' in commande.contenu_fichier
    assert "origin=Docker" in etape.check and "apt-config dump" in etape.check
    texte = " ".join((_ETAPES["installer_docker"].essentiel,
                      _ETAPES["installer_docker"].bilan))
    assert "arriveront ensuite avec celles d'Ubuntu" not in texte
    assert "arriveront avec celles d'Ubuntu" not in texte


def test_conseil_sftp_lie_le_port_au_reseau_local():
    """`- 2022:2022` publiait aussi en IPv6, au-dessus d'ufw."""
    texte = _ETAPES["sftpgo"].aller_plus_loin
    assert "`- __HOST_LAN__:2022:2022`" in texte
    assert "`- 2022:2022` sous" not in texte


def test_groupe_docker_explique_la_cle_sans_phrase_de_passe():
    explication = _ETAPES["groupe_docker"].explication
    assert "id_gestionnaire" in explication and "phrase de passe" in explication


def test_gates_de_securisation_sont_manuelles_et_non_optionnelles():
    """Fenêtre de premier compte (Dockge/Kuma) ou identifiants par défaut (NPM) :
    ces trois étapes ne doivent JAMAIS être « Passer »-ables, contrairement à la
    plupart des étapes manuelles du parcours."""
    for eid in ("dockge_securiser", "kuma_securiser"):
        etape = _ETAPES[eid]
        assert etape.type == "manuelle", eid
        assert etape.optionnelle is False, eid


# ============================================================================
#                        IMAGES ÉPINGLÉES
# ============================================================================
def test_aucune_image_latest_ni_sans_tag():
    """Exception assumée : Glances (conteneur unique, aucune donnée persistante,
    aucun tag majeur flottant publié en amont) reste sur `:latest` pour rester
    visible par la détection de mises à jour (core/updates.py, qui ne compare que
    le digest d'UN MÊME tag — un pin exact y est invisible pour toujours)."""
    images = re.findall(r"image:\s*(\S+)", "\n".join(_TOUS_HEREDOCS))
    assert images, "aucune image trouvée dans les composes"
    for image in images:
        assert ":" in image, f"image sans tag : {image}"
        if image == "nicolargo/glances:latest":
            continue
        assert not image.endswith(":latest"), f"image en :latest : {image}"


def test_tous_les_services_redemarrent_seuls():
    blob = "\n".join(_TOUS_HEREDOCS)
    assert blob.count("image:") == blob.count("restart: unless-stopped")


# ============================================================================
#            PORTS PUBLIÉS ↔ OUVERTURE DU PARE-FEU (MÊME PORT)
# ============================================================================
def test_aucun_port_publie_sur_toutes_les_adresses():
    """Le socle ne publie plus aucun port sur toutes les adresses : tout écoute
    sur 127.0.0.1 et s'ouvre par l'application (NPM, qui publie 80/443, a
    déménagé dans le parcours d'accès)."""
    for heredoc in _TOUS_HEREDOCS:
        assert not re.findall(r"^\s+- \d+:\d+\s*$", heredoc, re.MULTILINE)


# ============================================================================
#     RÉSEAU INTERNE « proxy » — conversion : NPM devant, plus de port publié
# ============================================================================
def _compose_de(eid) -> str:
    hs = _heredocs(_ETAPES[eid])
    assert hs, f"{eid} : aucun compose écrit"
    return "\n".join(hs)


# Familles de réseaux (core/reseaux.py) : chaque application rejoint la sienne ;
# NPM et Uptime Kuma les rejoignent toutes ; Dockge n'en rejoint aucune.
_FAMILLE = {"glances": "supervision", "sftpgo": "fichiers"}


def _reseaux_du_compose(compose: str) -> set[str]:
    """Réseaux externes déclarés en bas du compose."""
    bas = compose.split("\nnetworks:\n")[-1]
    return set(re.findall(r"^  ([a-z0-9_-]+):\n    external: true", bas, re.MULTILINE))


def test_chaque_appli_rejoint_sa_famille_et_seulement_elle():
    for eid, famille in _FAMILLE.items():
        compose = _compose_de(eid)
        assert _reseaux_du_compose(compose) == {famille}, eid
        assert f"- {famille}" in compose, eid


def test_npm_et_kuma_rejoignent_toutes_les_familles():
    """Les deux seuls « passe-partout » : publier et surveiller chaque appli."""
    for eid in ("uptime_kuma",):
        compose = _compose_de(eid)
        assert _reseaux_du_compose(compose) == set(NOMS_FAMILLES), eid
        for famille in NOMS_FAMILLES:
            assert f"      - {famille}\n" in compose, (eid, famille)


def test_dockge_n_entre_dans_aucune_famille():
    """Il pilote Docker, donc tout le serveur : aucun réseau partagé, il s'ouvre
    par le tunnel SSH de l'application."""
    compose = _compose_de("dockge")
    assert "networks:" not in compose
    assert "proxy" not in compose


def test_plus_aucun_reseau_proxy():
    """L'ancien réseau unique `proxy` a été remplacé par les familles."""
    for etape in PARCOURS.etapes:
        for heredoc in _heredocs(etape):
            assert "- proxy" not in heredoc, etape.etape_id
        for shell in _shells(etape):
            assert "network create proxy" not in shell, etape.etape_id


# Interfaces d'administration : publiées sur le serveur seul (127.0.0.1), ouvertes
# par le tunnel SSH de l'appli — jamais sur toutes les adresses, où ufw ne les
# filtrerait pas (Docker publie au-dessus d'ufw).
_ADMIN = {"dockge": 5001, "uptime_kuma": 3001, "sftpgo": 8082}


def test_interfaces_admin_publiees_sur_le_serveur_seul():
    """Port lié à 127.0.0.1 : l'appli les ouvre par tunnel."""
    for eid, port in _ADMIN.items():
        compose = _compose_de(eid)
        assert re.search(rf"^\s+- 127\.0\.0\.1:{port}:\d+\s*$", compose, re.MULTILINE), eid
        assert not re.search(rf"^\s+- {port}:\d+\s*$", compose, re.MULTILINE), eid


def test_aucun_ufw_allow_pour_un_port_limite_au_serveur():
    """Une règle ufw pour un port qui n'écoute que sur 127.0.0.1 ferait croire à
    une ouverture qui n'existe pas — et ouvrirait le port si un jour le compose
    changeait."""
    autorises = set(re.findall(r"ufw allow (\d+)/tcp", "\n".join(
        s for e in PARCOURS.etapes for s in _shells(e)
    )))
    for eid, port in _ADMIN.items():
        assert str(port) not in autorises, eid


def test_interfaces_admin_ouvertes_par_l_appli_jamais_par_l_ip_lan():
    """Aucune adresse `http://__HOST_LAN__:<port>` pour ces interfaces : elle ne
    répondrait pas, et pousserait l'utilisateur à republier le port."""
    textes = "\n".join(
        str(getattr(e, champ) or "")
        for e in PARCOURS.etapes
        for champ in ("essentiel", "explication", "aller_plus_loin", "aide_echec", "bilan")
    )
    for port in _ADMIN.values():
        assert f"__HOST_LAN__:{port}" not in textes, port


def test_glances_rejoint_supervision_sans_reseau_host():
    """`pid: host` donne accès aux processus sans sacrifier le réseau Docker :
    le proxy joint Glances par son nom au lieu de repasser par l'IP LAN."""
    compose = _compose_de("glances")
    assert "network_mode: host" not in compose
    assert "- supervision" in compose
    assert "127.0.0.1:61208:61208" in compose


def test_les_familles_sont_creees_avant_toute_application():
    """Les réseaux par famille sont créés (idempotent) dans leur propre étape, tôt
    dans le parcours — avant Dockge et toute autre application — pour que chacune
    rejoigne la sienne dès son installation, sans reprise manuelle plus tard."""
    commandes = "\n".join(_shells(_ETAPES["reseaux_familles"]))
    for famille in NOMS_FAMILLES:
        assert famille in commandes, famille
    assert "docker network create" in commandes
    check = _ETAPES["reseaux_familles"].check
    for famille in NOMS_FAMILLES:
        assert f"docker network inspect {famille}" in check, famille
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert ids.index("reseaux_familles") < ids.index("dockge")


def test_glances_n_est_jamais_ouvert_au_reseau():
    """Glances n'a pas de mot de passe : aucune étape ne republie son port sur
    toutes les adresses ni ne l'ouvre dans ufw."""
    commandes = "\n".join(s for e in PARCOURS.etapes for s in _shells(e))
    assert "ufw allow 61208" not in commandes
    assert "61208:61208/61208:61208" not in commandes
    assert "glances_ouvrir_lan" not in _ETAPES


# ============================================================================
#                     SECRETS DE BASE DE DONNÉES
# ============================================================================
# Aucune application de ce parcours n'en génère plus depuis que listmonk (la
# seule stack à secret partagé, .env + ${POSTGRES_PASSWORD}) est passée au
# catalogue le 11/09/2026 — cette convention (__ALEA__, un secret partagé par
# les deux services d'une même étape) est désormais testée dans
# tests/test_catalogue.py (`test_alea_stable_par_etape_pour_les_stacks_a_secret`).
def test_aucun_mot_de_passe_en_dur():
    """Toute valeur de mot de passe est le jeton __ALEA__ ou une référence
    ${...} vers le .env, jamais un littéral en dur."""
    for ligne in "\n".join(_TOUS_HEREDOCS).splitlines():
        if re.search(r"(?i)password=", ligne):
            assert "__ALEA__" in ligne or "${" in ligne, (
                f"mot de passe en dur : {ligne.strip()}"
            )


# ============================================================================
#                        ORDRE DES COMMANDES
# ============================================================================
def test_depot_docker_ecrit_avant_apt_get_update():
    commandes = _shells(_ETAPES["installer_docker"])
    i_depot = _index_dans(commandes, r"sources\.list\.d/docker\.list")
    i_update = _index_dans(commandes, r"apt-get update")
    assert i_depot != -1 and i_update != -1
    assert i_depot < i_update, "apt-get update doit suivre l'ajout du dépôt"


def test_docker_installe_par_le_depot_officiel_pas_par_curl_pipe_shell():
    blob = "\n".join(_shells(_ETAPES["installer_docker"]))
    assert not re.search(r"curl[^|]*\|\s*(sudo\s+)?(sh|bash)", blob)


def test_ecritures_root_sans_pipe_vers_sudo():
    commandes = [s for e in PARCOURS.etapes for s in _shells(e)]
    assert not any(re.search(r"\|\s*sudo\b", s) for s in commandes)
    for cmd in _TOUS_HEREDOCS:
        assert cmd.startswith("sudo sh -c "), cmd


# ============================================================================
#                 SUBSTITUTION : {{.Names}} DOIT SURVIVRE
# ============================================================================
def test_template_docker_intact_apres_substitution():
    check = _ETAPES["dockge"].check
    assert "{{.Names}}" in check
    assert "{{.Names}}" in substituer_jetons(check, _JETONS)


def test_stacks_dir_substitue_dans_les_composes():
    compose = _heredocs(_ETAPES["dockge"])[0]
    assert "__STACKS_DIR__" in compose
    assert "/opt/stacks" in substituer_jetons(compose, _JETONS)


def test_sftpgo_a_un_container_name_explicite():
    """Sans `container_name:`, Compose aurait nommé le conteneur
    `sftpgo-sftpgo-1` (au lieu de `sftpgo`) — cassait
    `sudo docker logs sftpgo` dans l'aide de l'étape, et la rendait moins
    reconnaissable (Tableau de bord, sélecteur de conteneurs des sources de
    sauvegarde) que le reste du parcours. Corrigé le 25/08/2026."""
    fb = _compose_de("sftpgo")
    assert "container_name: sftpgo" in fb


def test_glances_observe_l_hote_via_le_socket_docker_en_lecture_seule():
    """Glances supervise l'hôte : mode web, PID hôte, socket Docker en RO.
    La lecture seule sur le socket est le point de sécurité à ne pas perdre."""
    compose = _heredocs(_ETAPES["glances"])[0]
    assert "glances -w" in compose, "Glances doit tourner en mode web"
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" in compose, (
        "le socket Docker doit être monté en lecture seule"
    )
    assert "pid: host" in compose
    assert "network_mode: host" not in compose


def test_glances_espace_ses_releves_et_l_etape_historique_les_applique():
    """Glances 5 mesure tout en continu (2 s par défaut, 13 à 26 % de processeur
    vus sur le serveur de Yannis) : la recette impose `-t 10`, aussi dans le
    compose étendu de l'historique, et l'étape historique relance la stack pour
    que Glances prenne ce réglage s'il tournait déjà."""
    assert "command: glances -w -t 10" in _heredocs(_ETAPES["glances"])[0]
    compose_etendu = [c for c in _heredocs(_ETAPES["glances_historique_serveur"])
                      if "glances_historique:" in c][0]
    assert "command: glances -w -t 10" in compose_etendu
    cmds = [c.shell for c in _ETAPES["glances_historique_serveur"].commandes]
    i_up = cmds.index("sudo docker compose -f __STACKS_DIR__/glances/compose.yaml up -d")
    i_force = next(i for i, c in enumerate(cmds) if "--force-recreate glances_historique" in c)
    assert i_up < i_force


# ============================================================================
#        SOURCES DE SAUVEGARDE DÉCLARÉES À L'INSTALLATION (brique 47)
# ============================================================================
_SPECS_BACKUP = {
    "dockge": (SPEC_BACKUP_DOCKGE, "dockge_backup", "declarer_backup_dockge"),
    "uptime_kuma": (SPEC_BACKUP_UPTIME_KUMA, "uptime_kuma_backup", "declarer_backup_uptime_kuma"),
    "sftpgo": (SPEC_BACKUP_SFTPGO, "sftpgo_backup", "declarer_backup_sftpgo"),
}


def test_glances_na_pas_detape_de_sauvegarde():
    """Glances n'a aucun volume applicatif (voir son compose) : rien à déclarer."""
    assert "glances_backup" not in _ETAPES


def test_etapes_backup_sont_des_actions_speciales_sans_commande():
    """N'exécutent rien sur le serveur — effet 100 % local (backup_sources.json).
    Pas de `check` possible : rien d'observable côté serveur pour cet effet."""
    for _app, (_spec, eid, action_id) in _SPECS_BACKUP.items():
        etape = _ETAPES[eid]
        assert etape.type == "speciale", eid
        assert etape.action_id == action_id, eid
        assert etape.commandes == (), eid
        assert etape.check is None, eid


def test_conteneurs_des_specs_backup_correspondent_aux_composes():
    """Les noms de conteneur des specs DOIVENT correspondre aux `container_name:`
    réels des composes — une divergence casserait l'archive/le dump en silence."""
    for app, (spec, _eid, _aid) in _SPECS_BACKUP.items():
        compose = _compose_de(app)
        if spec.archive is not None:
            assert f"container_name: {spec.archive.conteneur}" in compose, app
        if spec.base is not None:
            assert f"container_name: {spec.base.conteneur}" in compose, app


def test_aucune_appli_de_ce_parcours_ne_declare_de_base():
    """Depuis le départ de listmonk (seule stack à base) au catalogue, aucune
    source de sauvegarde déclarée ici n'a de composante `base=`."""
    for app, (spec, _eid, _aid) in _SPECS_BACKUP.items():
        assert spec.base is None, app


def test_specs_backup_sont_valides():
    for _app, (spec, _eid, _aid) in _SPECS_BACKUP.items():
        assert valider_sources([spec], []) == []


# ============================================================================
#                    SUPERVISION AUTOKUMA (brique 65)
# ============================================================================
def test_supervision_apres_toutes_les_applications():
    """« Générer les moniteurs de base » doit voir tout ce qui a été installé :
    les trois étapes de supervision arrivent APRÈS les applications du socle
    (SFTPGo compris), et l'étape reste rejouable après le parcours d'accès."""
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert ids.index("sftpgo_backup") < ids.index("autokuma")
    assert ids.index("generer_moniteurs_kuma") < ids.index("bilan")


def test_autokuma_ne_requiert_aucune_etape_optionnelle():
    """`Etat.PASSEE` (étape optionnelle sautée) n'est JAMAIS « en place »
    (core/parcours.py, `_EN_PLACE`) : si une étape de supervision requérait une
    étape optionnelle du parcours (Glances/SFTPGo/NPM/Pangolin), la
    sauter bloquerait la supervision pour toujours. Seule la POSITION dans
    `PARCOURS.etapes` (test ci-dessus) doit la faire tourner en dernier —
    jamais un `requiert` dessus."""
    optionnelles = {e.etape_id for e in PARCOURS.etapes if e.optionnelle}
    assert _ETAPES["autokuma"].requiert == ("kuma_securiser",)
    for eid in ("autokuma", "autokuma_identifiants", "generer_moniteurs_kuma"):
        assert not (set(_ETAPES[eid].requiert) & optionnelles), eid


def _compose_autokuma() -> str:
    return next(h for h in _TOUS_HEREDOCS if "container_name: autokuma" in h)


def test_autokuma_ne_monte_pas_docker_sock():
    """Condition non négociable de la brique 65 : mode fichiers seuls, jamais
    l'équivalent root que donnerait le socket Docker."""
    compose = _compose_autokuma()
    assert "docker.sock" not in compose
    assert "AUTOKUMA__DOCKER__ENABLED=false" in compose
    assert "AUTOKUMA__FILES__ENABLED=true" in compose
    assert "AUTOKUMA__ON_DELETE=keep" in compose


def test_autokuma_ne_publie_aucun_port():
    """Aucune interface à lui : rien à exposer, donc pas de `ufw allow` non plus
    (déjà couvert par `test_marqueurs_fake_apparies`/les tables FAKE ci-dessous,
    qui ne portent aucune entrée `ufw` pour `autokuma`)."""
    assert "ports:" not in _compose_autokuma()


def test_autokuma_identifiants_est_manuelle_sans_commande():
    """Le mot de passe du compte Kuma est CELUI DE L'UTILISATEUR (pas un secret
    généré par l'appli) : aucune commande sûre ne peut le faire voyager, donc
    aucune `Commande` sur cette étape — voir CLAUDE.md, secrets par stdin."""
    etape = _ETAPES["autokuma_identifiants"]
    assert etape.type == "manuelle"
    assert etape.commandes == ()
    assert etape.optionnelle is False


def test_generer_moniteurs_kuma_est_speciale_sans_check():
    """Une étape `speciale` voit son `check` ignoré par le moteur de toute
    façon (`core/parcours.py`, `_exec_check`) : ne pas en poser un qui
    laisserait croire à une garantie inexistante."""
    etape = _ETAPES["generer_moniteurs_kuma"]
    assert etape.type == "speciale"
    assert etape.action_id == "generer_moniteurs_kuma"
    assert etape.check is None
    assert etape.commandes == ()
    assert etape.requiert == ("autokuma_relancer",)


# ============================================================================
#      NON-RÉGRESSION : L'ORDRE DES FIXTURES NE MASQUE PAS LA BRIQUE 05
# ============================================================================
def _premiere_fixture(cmd: str) -> str:
    for motif, spec, _code in FIXTURES:
        if re.search(motif, cmd):
            return spec
    return "(aucune)"


def test_fixtures_brique05_non_masquees_par_la_brique14():
    """Les commandes `--project-directory` de la page Mises à jour gardent la leur."""
    for cmd in (
        build_compose_pull_cmd("/opt/stacks/nextcloud/compose.yaml", "/opt/stacks/nextcloud"),
        build_compose_up_cmd("/opt/stacks/nextcloud/compose.yaml", "/opt/stacks/nextcloud"),
    ):
        assert _premiere_fixture(cmd) == "fichier:compose_update.txt", cmd


def test_fixtures_brique14_gagnent_sur_leurs_propres_commandes():
    up = "sudo docker compose -f /opt/stacks/uptime-kuma/compose.yaml up -d"
    assert _premiere_fixture(up) == "fichier:compose_up_generique.txt"
    assert _premiere_fixture("cd /opt/dockge && sudo docker compose up -d") == \
        "fichier:compose_up_dockge.txt"


def test_hello_world_a_bien_sa_fixture():
    res = FakeSshService().run("sudo docker run --rm hello-world")
    assert res.exit_code == 0
    assert "Hello from Docker!" in res.stdout


# ============================================================================
#                       COHÉRENCE DU FAKE À ÉTAT
# ============================================================================
def test_marqueurs_fake_apparies():
    poses = {m for _rx, m in FAKE_ETAT}
    gardes = {m for _rx, m in FAKE_CHECKS}
    assert gardes <= poses, f"marqueurs gardés jamais posés : {gardes - poses}"


def test_aucun_check_ne_capte_une_commande_daction():
    """Un check à marqueur ne doit jamais court-circuiter une commande d'action."""
    actions = [substituer_jetons(s, _JETONS)
               for e in PARCOURS.etapes for s in _shells(e)]
    for motif, marqueur in FAKE_CHECKS:
        for cmd in actions:
            assert not re.search(motif, cmd), (
                f"FAKE_CHECKS « {motif} » ({marqueur}) capte l'action : {cmd[:70]}"
            )


# Relecture du 06/12/2026 : l'éditeur intégré crée déjà les `.env` en 600, le
# mode seul rendait l'étape « déjà faite » avant toute relance d'AutoKuma.
def test_relance_autokuma_prouvee_par_la_date_du_conteneur():
    etape = next(e for e in PARCOURS.etapes if e.etape_id == "autokuma_relancer")
    assert etape.check.count("sudo ") == 1
    assert "{{.Created}}" in etape.check and "stat -c %Y" in etape.check
    assert "grep -q votre_" in etape.check
    assert any("up -d --force-recreate" in c.shell for c in etape.commandes)
