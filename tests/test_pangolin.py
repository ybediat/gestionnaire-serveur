import pytest

from core.reseaux import NOMS_FAMILLES

from core.pangolin import (
    BADGER_VERSION,
    BLUEPRINT_EXEMPLE,
    GERBIL_VERSION,
    INCOMPATIBILITES_INSTALLATION,
    PANGOLIN_VERSION,
    TRAEFIK_VERSION,
    ErreurPangolin,
    compose_pangolin,
    configuration_dynamique_traefik,
    configuration_pangolin,
    configuration_traefik,
    extraire_jeton_initial,
    fichiers_installation,
    valider_parametres,
)


def _params():
    return valider_parametres(
        "Exemple.FR.", "pangolin.exemple.fr", "admin@exemple.fr"
    )


def test_parametres_normalises_et_bornes_au_domaine():
    p = _params()
    assert p.domaine == "exemple.fr"
    with pytest.raises(ErreurPangolin):
        valider_parametres("exemple.fr", "pangolin.autre.fr", "admin@exemple.fr")


def test_compose_epingle_les_trois_images_et_les_ports():
    compose = compose_pangolin()
    assert f"fosrl/pangolin:{PANGOLIN_VERSION}" in compose
    assert f"fosrl/gerbil:{GERBIL_VERSION}" in compose
    assert f"traefik:{TRAEFIK_VERSION}" in compose
    assert ":latest" not in compose
    for port in ("80:80", "443:443", "51820:51820/udp", "21820:21820/udp"):
        assert port in compose
    assert "network_mode: service:gerbil" in compose
    # Gerbil (donc Traefik) rejoint toutes les familles de réseaux.
    for famille in NOMS_FAMILLES:
        assert f"  {famille}:\n    external: true" in compose
        assert f"      - {famille}\n" in compose
    assert "proxy" not in compose.split("networks:")[-1]


def test_traefik_redemarre_apres_gerbil():
    """Traefik partage la pile réseau de Gerbil : lors d'un redémarrage Compose,
    Gerbil doit être démarré avant lui et suivre lui-même Pangolin sain."""
    compose = compose_pangolin()
    bloc_gerbil = compose.split("  gerbil:\n", 1)[1].split("  traefik:\n", 1)[0]
    bloc_traefik = compose.split("  traefik:\n", 1)[1].split("networks:\n", 1)[0]

    assert "pangolin:\n        condition: service_healthy\n        restart: true" in bloc_gerbil
    assert "gerbil:\n        condition: service_started\n        restart: true" in bloc_traefik
    assert "pangolin:\n        condition: service_healthy\n        restart: true" in bloc_traefik


def test_npm_installe_ne_bloque_pas_un_essai_pangolin():
    assert INCOMPATIBILITES_INSTALLATION == ("authelia", "wg-easy")
    assert "npm" not in INCOMPATIBILITES_INSTALLATION


def test_configs_reprennent_domaine_email_secret_et_badger():
    p = _params()
    config = configuration_pangolin(p, "a" * 64)
    assert 'dashboard_url: "https://pangolin.exemple.fr"' in config
    assert 'base_domain: "exemple.fr"' in config
    assert 'secret: "' + "a" * 64 + '"' in config
    assert "anonymous_usage: false" in config
    traefik = configuration_traefik(p)
    assert f'version: "{BADGER_VERSION}"' in traefik
    assert 'email: "admin@exemple.fr"' in traefik
    dynamique = configuration_dynamique_traefik(p)
    assert "Host(`pangolin.exemple.fr`)" in dynamique
    assert "http://pangolin:3000" in dynamique


def test_installation_fournit_tous_les_fichiers_et_un_secret_distinct():
    fichiers = fichiers_installation(_params())
    assert set(fichiers) == {
        "compose.yaml",
        "config/config.yml",
        "config/traefik/traefik_config.yml",
        "config/traefik/dynamic_config.yml",
        ".oppela-pangolin-v1",
    }
    assert "a" * 64 not in fichiers["config/config.yml"]
    assert "dashboard=pangolin.exemple.fr" in fichiers[".oppela-pangolin-v1"]


def test_jeton_initial_est_extrait_sans_reprendre_les_logs():
    sortie = "=== SETUP TOKEN GENERATED ===\nToken: abcDEF_1234567890\nUse this token\n"
    assert extraire_jeton_initial(sortie) == "abcDEF_1234567890"
    assert extraire_jeton_initial("Pangolin started") is None


def test_blueprint_exemple_cible_glances_derriere_le_sso():
    """Un exemple à coller, pas un fichier de la stack : il n'apparaît donc pas
    dans `fichiers_installation`. Il vise Glances (famille `supervision`),
    derrière l'authentification Pangolin — seule ressource active. Dockge n'y
    figure jamais : il pilote tout le serveur et n'est dans aucune famille."""
    assert "full-domain: glances.__DOMAINE__" in BLUEPRINT_EXEMPLE
    assert "hostname: glances" in BLUEPRINT_EXEMPLE
    assert "port: 61208" in BLUEPRINT_EXEMPLE
    assert "sso-enabled: true" in BLUEPRINT_EXEMPLE
    lignes_actives = [l for l in BLUEPRINT_EXEMPLE.splitlines() if not l.lstrip().startswith("#")]
    assert not any("dockge" in l for l in lignes_actives)
    assert "blueprint" not in fichiers_installation(_params())


def test_blueprint_exemple_lignes_commentees_se_decommentent_sans_espace_en_trop():
    """Chaque bloc optionnel (Uptime Kuma, SFTPGo) est commenté avec
    le `#` toujours en 3e colonne, sans espace après : retirer uniquement le
    `#` (pas de « # ») doit restituer la même indentation YAML que la
    ressource « glances » active (2/4/6/8 espaces), sans espace en trop."""
    lignes = BLUEPRINT_EXEMPLE.splitlines()
    attendu = {
        "  #uptime-kuma:": "  uptime-kuma:",
        "  #  name: Uptime Kuma": "    name: Uptime Kuma",
        "  #    sso-enabled: true": "      sso-enabled: true",
        "  #    - hostname: uptime-kuma": "      - hostname: uptime-kuma",
        "  #      port: 3001": "        port: 3001",
        "  #sftpgo-ferme:": "  sftpgo-ferme:",
        "  #sftpgo-ouvert:": "  sftpgo-ouvert:",
        "  #    sso-enabled: false": "      sso-enabled: false",
    }
    for commentee, decommentee_attendue in attendu.items():
        assert commentee in lignes, f"ligne absente du blueprint : {commentee!r}"
        decommentee = commentee[:2] + commentee[3:]  # retire uniquement le "#"
        assert decommentee == decommentee_attendue


def test_blueprint_exemple_porte_un_site_sur_chaque_cible():
    """Constaté le 11/09/2026 : Pangolin refuse un blueprint sans `site`
    (« Target site is required »). La seule ressource active (glances) le
    porte ; les autres restent en commentaire (Uptime Kuma, SFTPGo)."""
    assert "site: votre-identifiant-de-noeud" in BLUEPRINT_EXEMPLE
    assert "Réseau > Nœuds" in BLUEPRINT_EXEMPLE
    assert "Target site is required" in BLUEPRINT_EXEMPLE
    for commente in ("#uptime-kuma:", "#sftpgo-ferme:", "#sftpgo-ouvert:"):
        assert commente in BLUEPRINT_EXEMPLE
    # Toujours le nom du conteneur, jamais l'IP LAN (détour par le pare-feu → 504).
    assert "192.168.1.10" not in BLUEPRINT_EXEMPLE
    assert "port: 3001" in BLUEPRINT_EXEMPLE
    # SFTPGo : son entrée « drive » (8090), jamais le 8080 de l'administration
    # (15/11/2026, voir tests/test_sftpgo_drive.py).
    assert "port: 8090" in BLUEPRINT_EXEMPLE
    assert "port: 8080" not in BLUEPRINT_EXEMPLE
