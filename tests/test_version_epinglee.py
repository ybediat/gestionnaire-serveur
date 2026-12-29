"""Changer l'étiquette d'une image épinglée (core/version_epinglee.py)."""
import pytest

from core.version_epinglee import (
    ChangementImpossible,
    depot_normalise,
    etiquette_cible,
    peut_changer_seul,
    preparer_changement,
    separer_image,
)


@pytest.mark.parametrize("actuel, latest, attendu", [
    ("1.37.1", "1.37.2", "1.37.2"),
    ("v1.34", "1.35.2", "v1.35"),          # série : on garde la longueur
    ("16.4-alpine", "16.6", "16.6-alpine"),
    ("2.7.5", "v3.0.0", "3.0.0"),          # préfixe de l'ancienne étiquette
    ("1.37.2", "1.37.2", ""),              # rien de plus récent
    ("1.37.2", "1.37.1", ""),
    ("3.8.1", "3.9", ""),                  # correctif inconnu
    ("1.2.3-ls45", "1.2.4", ""),           # variante numérotée
    ("latest", "1.2.3", ""),
    ("1.2.3", "", ""),
])
def test_etiquette_cible(actuel, latest, attendu):
    assert etiquette_cible(actuel, latest) == attendu


def test_separer_image_et_depot():
    assert separer_image("ghcr.io:443/a/b:1.2@sha256:abc") == ("ghcr.io:443/a/b", "1.2")
    assert separer_image("localhost:5000/app") == ("localhost:5000/app", "")
    assert depot_normalise("docker.io/library/Postgres") == "postgres"


COMPOSE = (
    "services:\n"
    "  vaultwarden:\n"
    "    image: \"vaultwarden/server:1.37.1\"  # épinglé\r\n"
    "    restart: unless-stopped\n"
)


def test_literal_seule_la_ligne_change():
    c = preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [("/opt/stacks/vw/compose.yaml", COMPOSE)])
    assert c.image_apres == "vaultwarden/server:1.37.2"
    assert c.occurrences == 1 and not c.variable
    (f,) = c.fichiers
    assert f.apres == COMPOSE.replace("1.37.1", "1.37.2")


def test_depot_ecrit_autrement_dans_le_compose():
    texte = "services:\n  db:\n    image: docker.io/library/postgres:16.4\n"
    c = preparer_changement("postgres:16.4", "16.6", [("/c.yaml", texte)])
    assert "image: docker.io/library/postgres:16.6\n" in c.fichiers[0].apres


def test_image_partagee_par_deux_services():
    texte = ("services:\n  app:\n    image: nextcloud:30.0.1\n"
             "  cron:\n    image: nextcloud:30.0.1\n")
    c = preparer_changement("nextcloud:30.0.1", "30.0.4", [("/c.yaml", texte)])
    assert c.occurrences == 2
    assert c.fichiers[0].apres.count("nextcloud:30.0.4") == 2


def test_autre_etiquette_du_meme_depot_non_touchee():
    texte = ("services:\n  a:\n    image: redis:7.2\n  b:\n    image: redis:6.2\n")
    c = preparer_changement("redis:7.2", "7.4", [("/c.yaml", texte)])
    assert "redis:6.2" in c.fichiers[0].apres and "redis:7.4" in c.fichiers[0].apres


def test_variable_lue_dans_le_env():
    texte = "services:\n  vw:\n    image: vaultwarden/server:${VW_TAG}\n"
    premier = preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                                  [("/c.yaml", texte)])
    assert premier.variable == "VW_TAG" and not premier.fichiers
    env = "# réglages\nVW_TAG=1.37.1\nAUTRE=x\n"
    c = preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [("/c.yaml", texte)], ("/.env", env))
    (f,) = c.fichiers
    assert f.chemin == "/.env"
    assert f.apres == "# réglages\nVW_TAG=1.37.2\nAUTRE=x\n"


def test_variable_absente_du_env_valeur_par_defaut():
    texte = "services:\n  vw:\n    image: vaultwarden/server:${VW_TAG:-1.37.1}\n"
    c = preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [("/c.yaml", texte)], ("/.env", ""))
    assert "${VW_TAG:-1.37.2}" in c.fichiers[0].apres


def test_variable_introuvable_refusee():
    texte = "services:\n  vw:\n    image: vaultwarden/server:${VW_TAG}\n"
    with pytest.raises(ChangementImpossible):
        preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [("/c.yaml", texte)], ("/.env", "AUTRE=1\n"))


def test_env_change_depuis_la_verification():
    texte = "services:\n  vw:\n    image: vaultwarden/server:${VW_TAG}\n"
    with pytest.raises(ChangementImpossible):
        preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [("/c.yaml", texte)], ("/.env", "VW_TAG=1.36.0\n"))


def test_image_entiere_en_variable_refusee():
    texte = "services:\n  vw:\n    image: ${IMAGE}\n"
    with pytest.raises(ChangementImpossible):
        preparer_changement("vaultwarden/server:1.37.1", "1.37.2", [("/c.yaml", texte)])


def test_etiquette_introuvable_refusee():
    with pytest.raises(ChangementImpossible):
        preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [("/c.yaml", "services: {}\n")])


def test_pas_de_bouton_pour_une_base_en_version_majeure():
    assert peut_changer_seul("", "epingle_maj_dispo")
    assert peut_changer_seul("base de données", "epingle_maj_dispo")
    assert peut_changer_seul("cache", "epingle_majeure_dispo")
    assert not peut_changer_seul("base de données", "epingle_majeure_dispo")
    assert not peut_changer_seul("", "epingle_correctif_dispo")


def test_simulation_compose_vaultwarden():
    """Le mode fake sait lire le compose de vaultwarden, et ce qu'il rend se
    change bien de 1.37.1 en 1.37.2 (bouton « Passer en 1.37.2… »)."""
    import re
    from pathlib import Path

    from core.edition_fichier import analyser_lecture, build_lecture_cmd
    from core.fake_fixtures import FIXTURES
    from core.updates import build_index_digest_cmd

    def resoudre(cmd):
        return next(((spec, code) for motif, spec, code in FIXTURES
                     if re.search(motif, cmd)), (None, 127))

    chemin = "/opt/stacks/vaultwarden/compose.yaml"
    for sudo in (False, True):
        spec, code = resoudre(build_lecture_cmd(chemin, sudo=sudo))
        assert spec == "fichier:edition_lecture_compose_vaultwarden.txt" and code == 0
    texte = (Path(__file__).parent.parent / "fixtures"
             / "edition_lecture_compose_vaultwarden.txt").read_text(encoding="utf-8")
    lecture = analyser_lecture(texte)
    assert lecture.etat == "ok"
    c = preparer_changement("vaultwarden/server:1.37.1", "1.37.2",
                            [(chemin, lecture.contenu)])
    assert "image: vaultwarden/server:1.37.2\n" in c.fichiers[0].apres
    spec, code = resoudre(build_index_digest_cmd(c.image_apres))
    assert spec and code == 0


def test_est_majeure():
    from core.version_epinglee import est_majeure
    assert not est_majeure("1.37.1", "1.37.2")
    assert est_majeure("1", "2")
    assert est_majeure("0.14.0", "0.15.0")      # en 0.x, le 2e numéro compte
    assert not est_majeure("v0.14", "0.14.3")
