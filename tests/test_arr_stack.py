"""tests/test_arr_stack.py — invariants du parcours « Automatiser le téléchargement ».

Tests de DONNÉES (aucun Qt). Les garde-fous globaux (un sudo par commande,
commandes interdites, complétude fake, interfaces confinées) passent déjà par
`tests/test_parcours.py` et `tests/test_interfaces_admin.py`. On verrouille ici
les corrections du 15/11/2026 : dossier d'enregistrement de qBittorrent,
médiathèque sur le disque de données, contrôles confinés, PUID/PGID du compte
SSH, étape facultative Uptime Kuma.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys

import pytest

from core.fake_fixtures import FIXTURES
from core.parcours import charger_parcours, chemin_donnees_application, substituer_jetons

_charge = charger_parcours("arr_stack")
assert _charge is not None, "le parcours arr_stack doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

# (étape, conteneur, port de l'interface)
_APPLIS = (
    ("prowlarr", "prowlarr", 9696),
    ("qbittorrent", "qbittorrent", 8080),
    ("sonarr", "sonarr", 8989),
    ("radarr", "radarr", 7878),
    ("bazarr", "bazarr", 6767),
)


def _shells(etape_id: str) -> list[str]:
    return [c.shell for c in _ETAPES[etape_id].commandes]


def _contenu_ecrit(etape_id: str, suffixe: str) -> str:
    """Contenu du fichier écrit par l'étape dont le chemin finit par `suffixe`."""
    for c in _ETAPES[etape_id].commandes:
        if c.fichier and c.fichier.endswith(suffixe):
            return c.contenu_fichier
    raise AssertionError(f"{etape_id} : aucun fichier {suffixe}")


def _index(etape_id: str, motif: str) -> int:
    for i, shell in enumerate(_shells(etape_id)):
        if re.search(motif, shell):
            return i
    raise AssertionError(f"{etape_id} : aucune commande « {motif} »")


# ── Médiathèque ─────────────────────────────────────────────────────────────
def test_mediatheque_montee_au_meme_chemin_absolu():
    """Les trois applications qui touchent aux fichiers montent le MÊME dossier,
    par le jeton qui suit l'option « données sur un autre disque »."""
    for eid in ("qbittorrent", "sonarr", "radarr", "bazarr"):
        compose = _contenu_ecrit(eid, "compose.yaml")
        assert "- __MEDIATHEQUE_DIR__:/data\n" in compose, eid
        assert "../mediatheque" not in compose, eid
    assert "/data" not in _contenu_ecrit("prowlarr", "compose.yaml")


def test_plus_aucun_chemin_historique_en_dur():
    """`__STACKS_DIR__/mediatheque` ne doit plus apparaître dans les commandes,
    checks et textes : seulement le jeton."""
    for etape in PARCOURS.etapes:
        textes = [etape.check or "", etape.verification or "", etape.explication,
                  etape.aide_echec, etape.bilan] + _shells(etape.etape_id)
        for texte in textes:
            assert "__STACKS_DIR__/mediatheque" not in texte, etape.etape_id


def test_jeton_mediatheque_suit_le_disque_de_donnees():
    assert chemin_donnees_application(False, "", "mediatheque", "/opt/stacks/mediatheque") \
        == "/opt/stacks/mediatheque"
    assert chemin_donnees_application(True, "/mnt/donnees", "mediatheque",
                                      "/opt/stacks/mediatheque") == "/mnt/donnees/mediatheque"


# ── qBittorrent : dossier d'enregistrement ──────────────────────────────────
def test_qbittorrent_enregistre_dans_le_dossier_partage():
    conf = _contenu_ecrit("qbittorrent", "qBittorrent/qBittorrent.conf")
    lignes = {ligne.strip() for ligne in conf.splitlines()}
    assert "Session\\DefaultSavePath=/data/downloads/" in lignes
    assert "Connection\\UPnP=false" in lignes
    assert "/downloads/" not in conf.replace("/data/downloads/", "")


def test_conf_qbittorrent_posee_avant_le_premier_demarrage_sans_ecraser():
    i_conf = _index("qbittorrent", r"qBittorrent\.conf")
    i_up = _index("qbittorrent", r"compose\.yaml up -d")
    assert i_conf < i_up
    # Écriture sans écrasement : une configuration existante reste intacte.
    assert "then exit 0; fi" in _shells("qbittorrent")[i_conf]


# ── Contrôles confinés ──────────────────────────────────────────────────────
def test_check_verifie_que_l_interface_reste_sur_le_serveur():
    for eid, conteneur, port in _APPLIS:
        check = _ETAPES[eid].check
        assert f"docker port {conteneur} {port}/tcp" in check, eid
        assert "State.Running" in check, eid


# ── PUID/PGID ───────────────────────────────────────────────────────────────
def test_puid_pgid_lus_dans_le_env_de_la_stack():
    for eid, _c, _p in _APPLIS:
        compose = _contenu_ecrit(eid, "compose.yaml")
        assert "- PUID=${PUID:-1000}\n" in compose, eid
        assert "- PGID=${PGID:-1000}\n" in compose, eid
        assert "PUID=1000\n" not in compose, eid
        # Le .env est écrit avant le démarrage.
        assert _index(eid, rf"{eid}/\.env") < _index(eid, r"compose\.yaml up -d"), eid


# Le script tourne sur le serveur (sh + id) : sur le PC Windows, on ne peut pas le jouer.
_SANS_SH = pytest.mark.skipif(
    sys.platform.startswith("win") or shutil.which("sh") is None,
    reason="script serveur : nécessite sh et id (Linux)",
)


def _executer_env(tmp_path, compte: str) -> str:
    """Joue le script du .env (sans sudo) dans un dossier temporaire."""
    shell = next(s for s in _shells("sonarr") if "/.env" in s)
    script = substituer_jetons(shell, {"__STACKS_DIR__": str(tmp_path), "__USER__": compte})
    (tmp_path / "sonarr").mkdir(exist_ok=True)
    subprocess.run(["sh", "-c", script.replace("sudo ", "", 1)], check=True)
    return (tmp_path / "sonarr" / ".env").read_text(encoding="utf-8")


@_SANS_SH
def test_env_root_ou_inconnu_retombe_sur_1000(tmp_path):
    assert _executer_env(tmp_path, "root") == "PUID=1000\nPGID=1000\n"
    (tmp_path / "sonarr" / ".env").unlink()
    assert _executer_env(tmp_path, "compte_qui_n_existe_pas") == "PUID=1000\nPGID=1000\n"


@_SANS_SH
def test_env_existant_jamais_remplace(tmp_path):
    (tmp_path / "sonarr").mkdir()
    (tmp_path / "sonarr" / ".env").write_text("PUID=42\n", encoding="utf-8")
    assert _executer_env(tmp_path, "root") == "PUID=42\n"


def test_chown_mediatheque_au_meme_compte_que_le_env():
    chown = next(s for s in _shells("dossiers_partages") if "chown" in s)
    assert '"$u:$g"' in chown and "id -u __USER__" in chown
    assert "1000:1000" not in chown


# ── Petites cohérences ─────────────────────────────────────────────────────
def test_verification_du_dossier_partage_regarde_aussi_le_reseau():
    etape = _ETAPES["dossiers_partages"]
    assert etape.verification == etape.check
    assert "docker network inspect arr" in etape.verification


def test_port_d_echange_dit_le_cas_du_serveur_loue():
    assert "VPS" in _ETAPES["qbittorrent"].explication


# ── Uptime Kuma ─────────────────────────────────────────────────────────────
def test_etape_kuma_facultative_et_non_concernee_sans_kuma():
    etape = _ETAPES["kuma"]
    assert etape.optionnelle
    assert "uptime-kuma" in (etape.condition or "")
    assert _shells("kuma") == ["docker network connect arr uptime-kuma"]
    assert etape.verification == etape.check


def test_fixtures_specifiques_avant_les_generiques():
    """Les nouvelles commandes trouvent LEUR fixture, pas `\\buptime\\b`/`\\becho\\b`."""
    jetons = {"__STACKS_DIR__": "/opt/stacks", "__USER__": "yannis",
              "__MEDIATHEQUE_DIR__": "/opt/stacks/mediatheque"}
    commandes = [
        _ETAPES["kuma"].condition,
        "docker network connect arr uptime-kuma",
        next(s for s in _shells("sonarr") if "/.env" in s),
        next(s for s in _shells("dossiers_partages") if "chown" in s),
    ]
    for cmd in commandes:
        cible = substituer_jetons(cmd, jetons)
        premier = next(rx for rx, _spec, _code in FIXTURES if re.search(rx, cible))
        assert premier not in (r"\buptime\b", r"\becho\b"), (cmd, premier)


# ── Jellyfin (catalogue) sur la même médiathèque ───────────────────────────
def test_jellyfin_lit_la_mediatheque_en_lecture_seule():
    from parcours.catalogue import _COMPOSE_JELLYFIN

    assert "- __MEDIATHEQUE_DIR__:/media:ro" in _COMPOSE_JELLYFIN
    assert "./media" not in _COMPOSE_JELLYFIN
    jellyfin = {e.etape_id: e for e in charger_parcours("catalogue")[0].etapes}["jellyfin"]
    prepa = next(c.shell for c in jellyfin.commandes if "__MEDIATHEQUE_DIR__/films" in c.shell)
    # Jamais de chown récursif sur une médiathèque peut-être déjà pleine.
    assert "chown -R" not in prepa and '"$u:$g"' in prepa


# ── Versions et Bazarr (15/11/2026) ─────────────────────────────────────────
def test_images_en_latest_pour_suivre_les_correctifs():
    """Exception assumée à la règle des tags épinglés : la page Mises à jour ne
    signale une nouvelle version que si l'étiquette suit les sorties."""
    for eid, _c, _p in _APPLIS:
        images = re.findall(r"image:\s*(\S+)", _contenu_ecrit(eid, "compose.yaml"))
        assert images == [f"lscr.io/linuxserver/{eid}:latest"], eid


def test_bazarr_facultatif_et_hors_prerequis_de_relier():
    assert _ETAPES["bazarr"].optionnelle
    assert "bazarr" not in _ETAPES["relier"].requiert
    assert "Bazarr" in _ETAPES["relier"].explication


# ── Médiathèque dans SFTPGo ─────────────────────────────────────────────────
def test_sftpgo_etape_facultative_sans_fenetre_et_conditionnelle():
    # Plus de fenêtre (02/01/2027) : copie du compose gardée, SFTPGo seul
    # redémarre ; la vérification constate les montages.
    etape = _ETAPES["sftpgo"]
    assert etape.optionnelle and not etape.sensible
    assert etape.condition == "test -f __STACKS_DIR__/sftpgo/compose.yaml"
    assert etape.verification == etape.check


def _script_sftpgo(tmp_path) -> str:
    shell = next(c for c in _shells("sftpgo") if "avant-mediatheque" in c)
    return substituer_jetons(shell, {
        "__STACKS_DIR__": str(tmp_path), "__MEDIATHEQUE_DIR__": "/srv/media",
    }).replace("sudo ", "", 1)


@_SANS_SH
def test_sftpgo_volumes_ajoutes_une_fois_avec_copie(tmp_path):
    from parcours.docker_apps import _COMPOSE_SFTPGO

    dossier = tmp_path / "sftpgo"
    dossier.mkdir()
    compose = dossier / "compose.yaml"
    compose.write_text(_COMPOSE_SFTPGO, encoding="utf-8")
    for _ in range(2):          # idempotent : chaque ligne n'est ajoutée qu'une fois
        subprocess.run(["sh", "-c", _script_sftpgo(tmp_path)], check=True)
    texte = compose.read_text(encoding="utf-8")
    assert texte.count("- /srv/media:/srv/mediatheque:ro\n") == 1
    assert texte.count("- /srv/media/perso:/srv/perso\n") == 1
    assert texte.index("./config:/var/lib/sftpgo") < texte.index("/srv/mediatheque")
    assert (dossier / "compose.yaml.avant-mediatheque").read_text(encoding="utf-8") \
        == _COMPOSE_SFTPGO


@_SANS_SH
def test_sftpgo_installation_en_lecture_seule_completee_par_perso(tmp_path):
    """Un compose déjà passé par l'ancienne étape (médiathèque seule) reçoit
    `perso`, et sa copie de sécurité d'origine n'est pas écrasée."""
    from parcours.docker_apps import _COMPOSE_SFTPGO

    dossier = tmp_path / "sftpgo"
    dossier.mkdir()
    ancien = _COMPOSE_SFTPGO.replace(
        "./config:/var/lib/sftpgo\n",
        "./config:/var/lib/sftpgo\n      - /srv/media:/srv/mediatheque:ro\n",
    )
    (dossier / "compose.yaml").write_text(ancien, encoding="utf-8")
    (dossier / "compose.yaml.avant-mediatheque").write_text(_COMPOSE_SFTPGO, encoding="utf-8")
    subprocess.run(["sh", "-c", _script_sftpgo(tmp_path)], check=True)
    texte = (dossier / "compose.yaml").read_text(encoding="utf-8")
    assert texte.count(":/srv/mediatheque:ro") == 1
    assert texte.count("- /srv/media/perso:/srv/perso\n") == 1
    assert (dossier / "compose.yaml.avant-mediatheque").read_text(encoding="utf-8") \
        == _COMPOSE_SFTPGO


@_SANS_SH
def test_sftpgo_compose_personnalise_jamais_touche(tmp_path):
    dossier = tmp_path / "sftpgo"
    dossier.mkdir()
    compose = dossier / "compose.yaml"
    compose.write_text("services:\n  sftpgo:\n    image: x\n", encoding="utf-8")
    assert subprocess.run(["sh", "-c", _script_sftpgo(tmp_path)],
                          capture_output=True).returncode == 1
    assert compose.read_text(encoding="utf-8") == "services:\n  sftpgo:\n    image: x\n"
    assert not (dossier / "compose.yaml.avant-mediatheque").exists()


def test_perso_cree_avant_le_redemarrage_et_donne_a_sftpgo():
    shells = _shells("sftpgo")
    i_perso = next(i for i, c in enumerate(shells) if "perso/films" in c)
    i_up = next(i for i, c in enumerate(shells) if "up -d" in c)
    assert i_perso < i_up
    assert "chown 1000:1000" in shells[i_perso] and "chown -R" not in shells[i_perso]


# ── Seerr : demandes des proches (06/12/2026) ───────────────────────────────
def test_seerr_facultatif_image_officielle_en_latest():
    """Jellyseerr et Overseerr ont fusionné dans Seerr (février 2026) : l'image
    figée `fallenbagel/jellyseerr` ne doit pas revenir."""
    etape = _ETAPES["seerr"]
    assert etape.optionnelle
    compose = _contenu_ecrit("seerr", "compose.yaml")
    assert re.findall(r"image:\s*(\S+)", compose) == ["ghcr.io/seerr-team/seerr:latest"]
    assert "jellyseerr" not in compose
    assert "init: true" in compose


def test_seerr_rejoint_medias_et_arr_et_reste_confine():
    compose = _contenu_ecrit("seerr", "compose.yaml")
    # Famille de Jellyfin (comptes, publication) + réseau des *arr (demandes).
    assert "      - medias\n" in compose and "      - arr\n" in compose
    assert "- 127.0.0.1:5055:5055\n" in compose
    # Seerr ne touche jamais à la médiathèque.
    assert "/data" not in compose and "__MEDIATHEQUE_DIR__" not in compose
    check = _ETAPES["seerr"].check
    assert "docker port seerr 5055/tcp" in check and "State.Running" in check


def test_seerr_config_au_compte_du_conteneur_avant_le_demarrage():
    i_chown = _index("seerr", r"chown -R 1000:1000 \S+/seerr/config$")
    i_reseau = _index("seerr", r"docker network create medias")
    i_up = _index("seerr", r"compose\.yaml up -d")
    assert i_chown < i_up and i_reseau < i_up


def test_seerr_dit_de_finir_l_assistant_avant_de_publier():
    textes = _ETAPES["seerr"].explication + _ETAPES["seerr"].bilan
    assert "avant" in textes.lower() and "seerr:5055" in _ETAPES["seerr"].bilan
    assert "menuLinks" in _ETAPES["seerr"].aller_plus_loin


def test_seerr_sauvegarde_a_froid_de_sa_config():
    from parcours.arr_stack import SPEC_BACKUP_SEERR

    arc = SPEC_BACKUP_SEERR.archive
    assert (arc.conteneur, arc.base, arc.mode) == ("seerr", "/app/config", "arret")


# ── Relecture de l'étape Seerr et fuseau du PC (12/12/2026) ─────────────────
def test_fuseau_du_pc_dans_tous_les_composes():
    """Plus de `TZ=Europe/Paris` en dur : le fuseau du PC, comme Base saine."""
    composes = [
        c.contenu_fichier for e in PARCOURS.etapes for c in e.commandes
        if c.fichier and c.fichier.endswith("compose.yaml")
    ]
    assert len(composes) == 6  # 5 applications + Seerr
    for compose in composes:
        assert "- TZ=__FUSEAU__\n" in compose
        assert "Europe/Paris" not in compose


def test_seerr_healthcheck_officiel():
    compose = _contenu_ecrit("seerr", "compose.yaml")
    assert "healthcheck:" in compose
    assert "http://localhost:5055/api/v1/settings/public" in compose
    assert "start_period: 20s" in compose


def test_seerr_requiert_radarr_et_sonarr_et_garde_jellyfin_avant_tout():
    etape = _ETAPES["seerr"]
    assert {"radarr", "sonarr"} <= set(etape.requiert)
    shells = _shells("seerr")
    garde = shells[0]
    # Lecture seule, sans sudo, avant toute écriture.
    assert garde.startswith("docker inspect jellyfin ") and "sudo" not in garde
    assert "docker inspect jellyseerr" in garde
    assert "Jellyfin" in etape.essentiel and "Relier" in etape.essentiel


def test_seerr_garde_refuse_sans_jellyfin_ou_avec_jellyseerr(tmp_path):
    """La garde, jouée avec un faux `docker` : refuse sans Jellyfin, refuse s'il
    reste un Jellyseerr, passe sinon."""
    from parcours.arr_stack import _GARDE_SEERR

    if shutil.which("sh") is None:
        pytest.skip("sh absent (Windows)")
    faux = tmp_path / "docker"

    def jouer(presents: str) -> subprocess.CompletedProcess:
        faux.write_text(
            "#!/bin/sh\ncase \" $PRESENTS \" in *\" $2 \"*) exit 0;; esac; exit 1\n",
            encoding="utf-8",
        )
        faux.chmod(0o755)
        env = {"PATH": f"{tmp_path.as_posix()}:/usr/bin:/bin", "PRESENTS": presents}
        return subprocess.run(["sh", "-c", _GARDE_SEERR], env=env,
                              capture_output=True, text=True)

    assert jouer("jellyfin").returncode == 0
    refus = jouer("")
    assert refus.returncode == 1 and "Jellyfin introuvable" in refus.stderr
    double = jouer("jellyfin jellyseerr")
    assert double.returncode == 1 and "Jellyseerr" in double.stderr


def test_seerr_publication_sans_sso_et_adresses_publiques():
    texte = _ETAPES["seerr"].explication
    assert "External URL" in texte and "Application URL" in texte
    assert "Enable Proxy Support" in texte
    assert "SSO" in texte and "Authelia" in texte
    assert "Enable New Jellyfin Sign-In" in texte and "Email" in texte
    assert "Jellyseerr" in _ETAPES["seerr"].aide_echec
    assert "seq 1 30" in _ETAPES["seerr"].verification
