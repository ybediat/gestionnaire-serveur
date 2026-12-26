"""Déplacer la médiathèque vers un autre disque (26/11/2026) — logique pure.

Choix de Yannis : copier, vérifier, basculer les stacks ; l'ancienne
médiathèque reste intacte (l'appli ne supprime jamais un dossier entier).
"""
import shlex
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from core import mediatheque as m
from core.ssh import FakeSshService


def _config(**valeurs):
    class Config:
        def get(self, cle):
            if cle not in valeurs:
                raise KeyError(cle)
            return valeurs[cle]
    return Config()


def _conteneur(nom, stack="", running=True):
    return SimpleNamespace(
        name=nom, running=running,
        compose_file=f"/opt/stacks/{stack}/compose.yaml" if stack else "",
        compose_dir=f"/opt/stacks/{stack}" if stack else "",
    )


def _bind(conteneur, source):
    return SimpleNamespace(container="/" + conteneur, source=source, destination="/x")


def test_chemin_mediatheque_suit_le_deplacement_puis_les_parcours():
    assert m.chemin_mediatheque(_config(stacks_dir="/opt/stacks/")) == "/opt/stacks/mediatheque"
    assert m.chemin_mediatheque(_config(
        stacks_dir="/opt/stacks", install_apps_data_external=True,
        install_apps_data_root="/mnt/data")) == "/mnt/data/mediatheque"
    # Déplacée : son chemin l'emporte (lecture normalisée).
    config = _config(stacks_dir="/opt/stacks", mediatheque_dir=" /mnt/films/mediatheque/ ")
    assert m.chemin_mediatheque(config) == "/mnt/films/mediatheque"
    assert m.mediatheque_deplacee(_config(mediatheque_dir="/mnt/a b")) == ""


def test_utilisation_trouve_les_stacks_et_refuse_hors_compose():
    binds = [_bind("jellyfin", "/opt/stacks/mediatheque"),
             _bind("sonarr", "/opt/stacks/mediatheque/series"),
             _bind("radarr", "/opt/stacks/mediatheque"),
             _bind("autre", "/opt/stacks/mediatheque2"),
             _bind("vieux", "/opt/stacks/mediatheque")]
    conteneurs = [_conteneur("jellyfin", "jellyfin"), _conteneur("sonarr", "arr"),
                  _conteneur("radarr", "arr", running=False), _conteneur("autre", "x"),
                  _conteneur("vieux")]
    u = m.utilisation("/opt/stacks/mediatheque", binds, conteneurs)
    assert u.conteneurs == ["jellyfin", "radarr", "sonarr", "vieux"]
    assert u.en_marche == ["jellyfin", "sonarr", "vieux"]
    assert u.stacks == [("/opt/stacks/jellyfin/compose.yaml", "/opt/stacks/jellyfin"),
                        ("/opt/stacks/arr/compose.yaml", "/opt/stacks/arr")]
    assert u.hors_compose == ["vieux"]


def test_garde_destination():
    assert m.garde_destination("/opt/stacks/mediatheque", "/mnt/films") is None
    assert "déjà" in m.garde_destination("/mnt/films/mediatheque", "/mnt/films")
    assert m.garde_destination("/opt/stacks/mediatheque", "/etc")


def test_mesure_et_place():
    mesure = m.parse_mesure("30000000000\n62100000000 42900000000\n")
    assert (mesure.taille, mesure.libre, mesure.utilise) == (30000000000, 62100000000, 42900000000)
    assert m.place_suffisante(mesure)
    assert not m.place_suffisante(m.Mesure(taille=60 << 30, libre=61 << 30))
    assert m.parse_mesure("") is None


def test_suivi():
    assert m.parse_suivi("etat=active\ncode=\nutilise=12\n").etat == m.EN_COURS
    fini = m.parse_suivi("etat=inactive\r\ncode=0\nutilise=99\n")
    assert (fini.etat, fini.code, fini.utilise) == (m.REUSSIE, 0, 99)
    assert m.parse_suivi("etat=inactive\ncode=23\n").etat == m.ECHOUEE
    # Unité finie sans code (machine redémarrée en pleine copie) : échec.
    assert m.parse_suivi("etat=inactive\ncode=\n").etat == m.ECHOUEE
    assert m.parse_suivi("etat=\ncode=\n").etat == ""


def test_copie_garde_et_ne_supprime_rien():
    script = shlex.split(m.build_copie_cmd("/opt/stacks/mediatheque", "/mnt/films"))[3]
    assert script.index("mountpoint -q") < script.index("systemd-run")
    assert "ls -A" in script                     # arrivée vide exigée
    assert "rsync -aHAX --numeric-ids /opt/stacks/mediatheque/ /mnt/films/mediatheque/" in script
    assert "--delete" not in script and "rm -r" not in script and "remove-source" not in script
    reprise = shlex.split(m.build_copie_cmd("/opt/stacks/mediatheque", "/mnt/films", True))[3]
    assert "ls -A" not in reprise
    for mauvais in ("/opt/a b", "/opt/$(id)", "/", "/opt/../etc"):
        with pytest.raises(m.ErreurMediatheque):
            m.build_copie_cmd(mauvais, "/mnt/films")


def test_bascule_remplace_seulement_la_mediatheque(tmp_path):
    dossier = tmp_path / "arr"
    dossier.mkdir()
    compose = dossier / "compose.yaml"
    compose.write_text(
        "    volumes:\n"
        "      - /opt/stacks/mediatheque:/data\n"
        "      - /opt/stacks/mediatheque/perso:/srv/perso\n"
        "      - /opt/stacks/mediatheque2:/autre\n"
        # Relecture du 26/11/2026 : un AUTRE chemin qui finit pareil.
        "      - /srv/opt/stacks/mediatheque:/ailleurs\n", encoding="utf-8")
    (dossier / ".env").write_text("MEDIA=/opt/stacks/mediatheque\n", encoding="utf-8")
    # Chemin de serveur fictif (un chemin Windows « C:/… » serait refusé par
    # la garde), remplacé par le dossier de test au moment d'exécuter.
    cmd = m.build_bascule_cmd("/srv/essai/arr/compose.yaml", "/srv/essai/arr",
                              "/opt/stacks/mediatheque", "/mnt/films")
    assert cmd.startswith("sudo sh -c ")
    sh = shutil.which("sh")
    if sh is None or not shutil.which("sed"):
        pytest.skip("pas de shell POSIX ici")
    script = shlex.split(cmd)[3].replace("/srv/essai/arr", dossier.as_posix())
    assert subprocess.run([sh, "-c", script]).returncode == 0
    assert compose.read_text(encoding="utf-8") == (
        "    volumes:\n"
        "      - /mnt/films/mediatheque:/data\n"
        "      - /mnt/films/mediatheque/perso:/srv/perso\n"
        "      - /opt/stacks/mediatheque2:/autre\n"
        "      - /srv/opt/stacks/mediatheque:/ailleurs\n")
    assert (dossier / ".env").read_text(encoding="utf-8") == "MEDIA=/mnt/films/mediatheque\n"
    # L'original est gardé, et jamais écrasé par une seconde bascule.
    avant = dossier / ("compose.yaml" + m.SUFFIXE_AVANT)
    assert "/opt/stacks/mediatheque:/data" in avant.read_text(encoding="utf-8")
    # Abandon après bascule (relecture du 26/11/2026) : retour exact à l'origine.
    retour = m.build_retour_cmd("/srv/essai/arr/compose.yaml", "/srv/essai/arr",
                                "/opt/stacks/mediatheque", "/mnt/films")
    assert m.SUFFIXE_AVANT not in retour
    script = shlex.split(retour)[3].replace("/srv/essai/arr", dossier.as_posix())
    assert subprocess.run([sh, "-c", script]).returncode == 0
    assert compose.read_text(encoding="utf-8") == avant.read_text(encoding="utf-8")
    assert (dossier / ".env").read_text(encoding="utf-8") == "MEDIA=/opt/stacks/mediatheque\n"


def test_scripts_sont_du_shell_valide(tmp_path):
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    for cmd in (m.build_copie_cmd("/opt/stacks/mediatheque", "/mnt/films"),
                m.build_suivi_cmd("/mnt/films"),
                m.build_verification_cmd("/opt/stacks/mediatheque", "/mnt/films"),
                m.build_mesure_cmd("/opt/stacks/mediatheque", "/mnt/films")):
        fichier = tmp_path / "s.sh"
        fichier.write_text(shlex.split(cmd)[-1], encoding="utf-8")
        assert subprocess.run([sh, "-n", str(fichier)]).returncode == 0, cmd


def test_toutes_les_commandes_ont_une_reponse_factice():
    ssh = FakeSshService()
    commandes = (
        m.build_mesure_cmd("/opt/stacks/mediatheque", "/mnt/films"),
        m.build_copie_cmd("/opt/stacks/mediatheque", "/mnt/films"),
        m.build_suivi_cmd("/mnt/films"),
        m.build_verification_cmd("/opt/stacks/mediatheque", "/mnt/films"),
        m.build_bascule_cmd("/opt/stacks/arr/compose.yaml", "/opt/stacks/arr",
                            "/opt/stacks/mediatheque", "/mnt/films"),
        m.build_retour_cmd("/opt/stacks/arr/compose.yaml", "/opt/stacks/arr",
                           "/opt/stacks/mediatheque", "/mnt/films"),
        m.build_arret_cmd(["jellyfin"]),
        m.build_redemarrage_cmd(["jellyfin"]),
    )
    for cmd in commandes:
        assert ssh.run(cmd).exit_code == 0, cmd
    assert m.parse_suivi(ssh.run(m.build_suivi_cmd("/mnt/films")).stdout).etat == m.REUSSIE
