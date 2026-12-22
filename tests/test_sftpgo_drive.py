"""tests/test_sftpgo_drive.py — entrée « drive » de SFTPGo (15/11/2026).

But verrouillé ici : le reverse proxy (NPM ou Pangolin) ne vise QUE l'entrée
drive de SFTPGo (port 8090, sans administration ni API), jamais le 8080 qui porte
l'administration ; et une installation antérieure se met à niveau sans perdre une
ligne ajoutée par un autre parcours. Tests de données, aucun Qt.
"""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from core.pangolin import BLUEPRINT_EXEMPLE
from core.parcours import charger_parcours
from parcours.docker_apps import (
    CHECK_SFTPGO_DRIVE,
    SCRIPT_SFTPGO_DRIVE,
    SFTPGO_ENV_DRIVE,
    SFTPGO_PORT_DRIVE,
    VERIF_SFTPGO_DRIVE,
    _COMPOSE_SFTPGO,
)
from parcours.acces_services import _BLUEPRINT_DRIVE_SFTPGO

_ACCES = charger_parcours("acces_services")
assert _ACCES is not None
_ETAPES = {e.etape_id: e for e in _ACCES[0].etapes}

# Compose écrit par le parcours Docker AVANT le 15/11/2026 (sans entrée drive),
# avec la ligne de médiathèque qu'ajoute le parcours *arr sous `./config`.
_COMPOSE_ANCIEN = """\
services:
  sftpgo:
    image: drakkan/sftpgo:v2.7.5
    container_name: sftpgo
    restart: unless-stopped
    ports:
      - 127.0.0.1:8082:8080
    volumes:
      - __SFTPGO_DATA_DIR__:/srv/sftpgo
      - ./config:/var/lib/sftpgo
      - __MEDIATHEQUE_DIR__:/srv/mediatheque:ro
    networks:
      - fichiers

networks:
  fichiers:
    external: true
"""


def test_compose_neuf_a_l_entree_drive_sans_admin_ni_api_et_sans_port_publie():
    for ligne in (
        "SFTPGO_HTTPD__BINDINGS__1__PORT=8090",
        "SFTPGO_HTTPD__BINDINGS__1__ENABLE_WEB_ADMIN=false",
        "SFTPGO_HTTPD__BINDINGS__1__ENABLE_REST_API=false",
        "SFTPGO_HTTPD__BINDINGS__1__ENABLE_WEB_CLIENT=true",
    ):
        assert f"      - {ligne}\n" in _COMPOSE_SFTPGO
    # Le 8090 n'est publié nulle part ; l'administration reste sur 127.0.0.1.
    assert "8090:" not in _COMPOSE_SFTPGO
    assert "      - 127.0.0.1:8082:8080\n" in _COMPOSE_SFTPGO
    # Lignes de repère dont dépendent la mise à niveau et le parcours *arr.
    assert "    restart: unless-stopped\n" in _COMPOSE_SFTPGO
    assert "      - ./config:/var/lib/sftpgo\n" in _COMPOSE_SFTPGO


def test_check_exige_les_reglages_de_securite_du_compose():
    """Le contrôle lit le conteneur (`.Config.Env`), pas le fichier, et exige
    le port + les deux interrupteurs coupés, tels qu'écrits dans le compose."""
    assert ".Config.Env" in CHECK_SFTPGO_DRIVE
    for ligne in SFTPGO_ENV_DRIVE[:3]:
        assert ligne in CHECK_SFTPGO_DRIVE
        assert f"      - {ligne}\n" in _COMPOSE_SFTPGO
    assert f"docker port sftpgo {SFTPGO_PORT_DRIVE}/tcp" in CHECK_SFTPGO_DRIVE
    assert "docker port sftpgo 8080/tcp" in CHECK_SFTPGO_DRIVE
    # Un seul sudo par commande (règle du moteur).
    assert CHECK_SFTPGO_DRIVE.count("sudo ") == 1


def test_verification_prouve_que_l_admin_et_l_api_sont_absentes_du_drive():
    assert ":8090" in VERIF_SFTPGO_DRIVE or "$ip:8090" in VERIF_SFTPGO_DRIVE
    assert "/web/client/login" in VERIF_SFTPGO_DRIVE
    assert re.search(r"/web/admin/login.*= 404", VERIF_SFTPGO_DRIVE)
    assert re.search(r"/api/v2/token.*= 404", VERIF_SFTPGO_DRIVE)


def test_proxy_vise_le_drive_jamais_l_administration():
    assert "port: 8090" in _BLUEPRINT_DRIVE_SFTPGO
    assert "hostname: sftpgo" in _BLUEPRINT_DRIVE_SFTPGO
    # Exemples commentés du blueprint Pangolin : SFTPGo sur 8090 uniquement.
    # Un bloc par ressource : du nom `#sftpgo-…:` jusqu'à sa ligne `site:`.
    blocs_sftpgo = re.findall(r"#sftpgo-\w+:.*?site: ", BLUEPRINT_EXEMPLE, re.S)
    assert len(blocs_sftpgo) == 2
    for bloc in blocs_sftpgo:
        assert "port: 8090" in bloc and "8080" not in bloc
    npm = _ETAPES["sftpgo_publier_npm"].explication
    assert "**Forward Port** `8090`" in npm
    assert "`8080`" not in npm


def test_etapes_du_drive_dans_les_deux_voies_qui_publient():
    prep = _ETAPES["sftpgo_drive"]
    assert set(prep.voie.split(",")) == {"pangolin", "modulaire"}
    assert prep.check == CHECK_SFTPGO_DRIVE
    assert prep.verification == VERIF_SFTPGO_DRIVE
    assert prep.condition == "test -f __STACKS_DIR__/sftpgo/compose.yaml"
    assert _ETAPES["sftpgo_publier_npm"].voie == "modulaire"
    assert _ETAPES["sftpgo_publier_pangolin"].voie == "pangolin"


# ── Mise à niveau d'une installation existante (exécute le vrai script) ──────
_SH = shutil.which("sh")
_SED_GNU = False
if _SH and shutil.which("sed"):
    _r = subprocess.run(["sed", "--version"], capture_output=True, text=True)
    _SED_GNU = _r.returncode == 0 and "GNU" in _r.stdout
_besoin_sh = pytest.mark.skipif(not _SED_GNU, reason="sh + sed GNU requis")


def _lancer(dossier) -> subprocess.CompletedProcess:
    script = SCRIPT_SFTPGO_DRIVE.replace("__STACKS_DIR__", str(dossier).replace("\\", "/"))
    return subprocess.run([_SH, "-c", script], capture_output=True, text=True)


def _preparer(tmp_path, contenu: str):
    (tmp_path / "sftpgo").mkdir()
    f = tmp_path / "sftpgo" / "compose.yaml"
    f.write_bytes(contenu.encode("utf-8"))
    return f


@_besoin_sh
def test_mise_a_niveau_rend_le_compose_neuf_et_garde_les_lignes_ajoutees(tmp_path):
    f = _preparer(tmp_path, _COMPOSE_ANCIEN)
    attendu = _COMPOSE_SFTPGO.replace(
        "      - ./config:/var/lib/sftpgo\n",
        "      - ./config:/var/lib/sftpgo\n      - __MEDIATHEQUE_DIR__:/srv/mediatheque:ro\n",
    )
    # La mise à niveau ne touche jamais à l'image : un serveur déjà installé
    # garde SA version (le pin du compose neuf évolue, lui, à chaque bump).
    attendu = re.sub(r"drakkan/sftpgo:\S+", "drakkan/sftpgo:v2.7.5", attendu)
    assert _lancer(tmp_path).returncode == 0
    assert f.read_bytes().decode("utf-8") == attendu
    sauvegarde = tmp_path / "sftpgo" / "compose.yaml.avant-drive"
    assert sauvegarde.read_bytes().decode("utf-8") == _COMPOSE_ANCIEN
    # Rejouée : rien ne bouge, la copie d'origine n'est pas écrasée.
    assert _lancer(tmp_path).returncode == 0
    assert f.read_bytes().decode("utf-8") == attendu
    assert sauvegarde.read_bytes().decode("utf-8") == _COMPOSE_ANCIEN


@_besoin_sh
def test_compose_neuf_n_est_pas_touche(tmp_path):
    f = _preparer(tmp_path, _COMPOSE_SFTPGO)
    assert _lancer(tmp_path).returncode == 0
    assert f.read_bytes().decode("utf-8") == _COMPOSE_SFTPGO
    assert not (tmp_path / "sftpgo" / "compose.yaml.avant-drive").exists()


@_besoin_sh
@pytest.mark.parametrize("contenu", [
    # Bloc environment déjà présent : on ne fusionne pas.
    _COMPOSE_ANCIEN.replace(
        "    restart: unless-stopped\n",
        "    restart: unless-stopped\n    environment:\n      - TZ=Europe/Paris\n",
    ),
    # Entrée n° 1 réglée à la main, administration non coupée.
    _COMPOSE_ANCIEN.replace(
        "    restart: unless-stopped\n",
        "    restart: unless-stopped\n    environment:\n"
        "      - SFTPGO_HTTPD__BINDINGS__1__PORT=9000\n",
    ),
    # Ligne de repère absente (compose personnalisé).
    _COMPOSE_ANCIEN.replace("    restart: unless-stopped\n", "    restart: always\n"),
])
def test_compose_personnalise_refuse_sans_rien_modifier(tmp_path, contenu):
    f = _preparer(tmp_path, contenu)
    r = _lancer(tmp_path)
    assert r.returncode == 1
    assert "Compose de SFTPGo modifié" in r.stderr
    assert f.read_bytes().decode("utf-8") == contenu
    assert not (tmp_path / "sftpgo" / "compose.yaml.avant-drive").exists()
