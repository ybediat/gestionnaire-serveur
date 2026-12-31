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


def test_pull_up_de_plusieurs_services():
    from core.updates import build_compose_pull_cmd, build_compose_up_cmd
    pull = build_compose_pull_cmd("/s/c.yaml", "/s", ["app", "cron"], "nc")
    up = build_compose_up_cmd("/s/c.yaml", "/s", ["app", "cron"], "nc")
    assert pull.endswith("pull --ignore-buildable app cron")
    assert "--no-deps" in up and up.endswith(" app cron")
    assert build_compose_up_cmd("/s/c.yaml", "/s", [], "nc").endswith("--wait-timeout 120")


def test_seuls_les_services_reecrits_sont_vises():
    texte = ("services:\n  app:\n    image: nextcloud:30.0.1\n"
             "  cron:\n    image: nextcloud:30.0.1\n"
             "  db:\n    image: postgres:alpine\n")
    c = preparer_changement("nextcloud:30.0.1", "30.0.4", [("/c.yaml", texte)], service="app")
    assert c.services == ["app", "cron"]


def test_variable_partagee_refusee():
    texte = ("services:\n  app:\n    image: vendor/app:${TAG}\n"
             "  worker:\n    image: other/worker:${TAG}\n")
    with pytest.raises(ChangementImpossible):
        preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte)],
                            ("/.env", "TAG=1.2\n"), service="app")
    texte2 = ("services:\n  app:\n    image: vendor/app:${TAG}\n"
              "    environment:\n      APP_VERSION: ${TAG}\n")
    with pytest.raises(ChangementImpossible):
        preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte2)],
                            ("/.env", "TAG=1.2\n"), service="app")


def test_deux_fichiers_refuses():
    texte = ("services:\n  app:\n    image: vendor/app:1.2\n"
             "  worker:\n    image: vendor/app:${T}\n")
    with pytest.raises(ChangementImpossible):
        preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte)],
                            ("/.env", "T=1.2\n"), service="app")


def test_image_en_variable_sur_un_autre_service_ignoree():
    texte = ("services:\n  app:\n    image: vendor/app:1.2\n"
             "  autre:\n    image: ${AUTRE_IMAGE}\n")
    c = preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte)], service="app")
    assert c.services == ["app"]


def test_registre_en_variable_refuse():
    texte = ("services:\n  app:\n    image: vendor/app:1.2\n"
             "  copie:\n    image: ${REG}/vendor/app:1.2\n")
    with pytest.raises(ChangementImpossible):
        preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte)], service="app")


def test_variable_vide_et_valeur_par_defaut():
    texte = "services:\n  app:\n    image: vendor/app:${TAG:-1.2}\n"
    c = preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte)],
                            ("/.env", "TAG=\n"), service="app")
    assert "${TAG:-1.3}" in c.fichiers[0].apres


def test_digest_retire_signale():
    texte = "services:\n  app:\n    image: vendor/app:1.2@sha256:abc\n"
    c = preparer_changement("vendor/app:1.2", "1.3", [("/c.yaml", texte)], service="app")
    assert c.digest_retire and "vendor/app:1.3\n" in c.fichiers[0].apres


@pytest.mark.parametrize("service, image, bloc", [
    ("mariadb", "yobasystems/alpine-mariadb:10.11", ""),
    ("mongo", "bitnami/mongodb:7.0", ""),
    ("search", "elasticsearch:8.15.0", ""),
    ("app-db", "vendor/custom:1", ""),
    ("stockage", "vendor/custom:1", "    volumes:\n      - ./d:/var/lib/postgresql/data\n"),
])
def test_ressemble_a_une_base(service, image, bloc):
    from core.version_epinglee import ressemble_a_une_base
    assert ressemble_a_une_base(service, image, bloc)


def test_pas_une_base():
    from core.version_epinglee import ressemble_a_une_base
    assert not ressemble_a_une_base("vaultwarden", "vaultwarden/server:1.37.1",
                                    "    volumes:\n      - ./data:/data\n")


def test_services_par_ligne():
    from core.version_epinglee import bloc_service
    texte = ("name: x\nservices:\n  app:\n    image: a:1\n    volumes:\n      - ./d:/d\n"
             "  db:\n    image: b:2\nvolumes:\n  d:\n")
    assert "image: b:2" in bloc_service(texte, "db")
    assert "image: a:1" in bloc_service(texte, "app") and "b:2" not in bloc_service(texte, "app")


def test_passage_coupe_par_la_deconnexion_est_signale_puis_oublie(monkeypatch):
    """La fin du flux ne revient pas après une déconnexion : le passage doit
    être signalé et oublié, sinon un échec ordinaire plus tard proposerait de
    « revenir » sur lui."""
    from types import SimpleNamespace
    import modules.updates as up

    erreurs, evenements = [], []
    monkeypatch.setattr(up, "show_error", lambda _p, t, m: erreurs.append(m))
    passage = {
        "contexte": {"logiciel": SimpleNamespace(service="vw"),
                     "stack": SimpleNamespace(name="vaultwarden"), "cible": "1.37.2"},
        "fichier": SimpleNamespace(chemin="/opt/stacks/vaultwarden/compose.yaml"),
        "sauvegarde": "/opt/stacks/vaultwarden/compose.yaml.bak-20261230-000000",
    }
    page = SimpleNamespace(_version_en_cours=passage,
                           _evenement=lambda t, n, d="": evenements.append(n))
    up.UpdatesPage._version_coupee(page)
    assert page._version_en_cours is None
    assert evenements == ["probleme"]
    assert "dit déjà 1.37.2" in erreurs[0] and ".bak-20261230" in erreurs[0]
    up.UpdatesPage._version_coupee(page)          # plus rien à signaler
    assert len(erreurs) == 1


def test_majeure_d_une_base():
    from core.version_epinglee import est_majeure
    assert est_majeure("8.0.36", "8.4.0", base=True, image="mysql:8.0.36")
    assert est_majeure("10.6", "10.11", base=True, image="mariadb:10.6")
    assert est_majeure("4.2", "4.4", base=True, image="mongo:4.2")
    assert not est_majeure("8.0.36", "8.0.39", base=True, image="mysql:8.0.36")
    assert not est_majeure("16.4", "16.6", base=True, image="postgres:16.4")
    assert est_majeure("16.4", "17.0", base=True, image="postgres:16.4")
    assert est_majeure("9.6", "9.7", base=True, image="postgres:9.6")
    assert not est_majeure("8.0.36", "8.4.0")      # hors base : 1er numéro


def test_saut_majeur():
    from core.version_epinglee import saut_majeur
    assert saut_majeur("32.0.5-apache", "34.0.1-apache") == 2
    assert saut_majeur("1", "2") == 1
    assert saut_majeur("0.14.0", "0.16.0") == 2
    assert saut_majeur("1.37.1", "1.37.2") == 0


def test_zeros_de_tete_gardes():
    assert etiquette_cible("2024.06.1", "2024.7.2") == "2024.07.2"
