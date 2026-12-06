"""Stockage persistant configurable du parcours Bases de données."""
from core.parcours import DeroulementParcours, charger_parcours


_charge = charger_parcours("bases_de_donnees")
assert _charge is not None
PARCOURS, _FAKE_ETAT, _FAKE_CHECKS = _charge
ETAPES = {etape.etape_id: etape for etape in PARCOURS.etapes}


class _Config:
    def __init__(self, externe=True, racine="/mnt/data"):
        self._valeurs = {
            "stacks_dir": "/opt/stacks",
            "backup_dir": "/srv/backups",
            "install_apps_data_external": externe,
            "install_apps_data_root": racine,
        }

    def get(self, cle):
        return self._valeurs[cle]


def _commandes(moteur, etape_id):
    return "\n".join(moteur.commandes_affichees(ETAPES[etape_id]))


def test_les_quatre_bases_ajoutent_le_nom_de_stack_a_la_racine():
    moteur = DeroulementParcours(PARCOURS, None, _Config(), user="root", host="h")
    attendus = {
        "mariadb_deploiement": ("/mnt/data/mariadb", "/var/lib/mysql"),
        "redis_deploiement": ("/mnt/data/redis", "/data"),
        "mongodb_deploiement": ("/mnt/data/mongodb", "/data/db"),
        "influxdb_deploiement": ("/mnt/data/influxdb", "/var/lib/influxdb2"),
    }
    for etape_id, (source, destination) in attendus.items():
        commandes = _commandes(moteur, etape_id)
        assert f"{source}:{destination}" in commandes
        assert f"mkdir -p /opt/stacks/{source.rsplit('/', 1)[-1]} {source}" in commandes
        assert "_DATA_DIR__" not in commandes


def test_option_desactivee_conserve_les_donnees_dans_chaque_stack():
    moteur = DeroulementParcours(
        PARCOURS, None, _Config(externe=False), user="root", host="h"
    )
    for nom, destination in (
        ("mariadb", "/var/lib/mysql"),
        ("redis", "/data"),
        ("mongodb", "/data/db"),
        ("influxdb", "/var/lib/influxdb2"),
    ):
        commandes = _commandes(moteur, f"{nom}_deploiement")
        assert f"/opt/stacks/{nom}/data:{destination}" in commandes


def test_influxdb_garde_sa_configuration_dans_la_stack():
    moteur = DeroulementParcours(PARCOURS, None, _Config(), user="root", host="h")
    assert "./config:/etc/influxdb2" in _commandes(moteur, "influxdb_deploiement")


def test_aucune_verification_ne_porte_de_mot_de_passe():
    """Une vérification passe au journal : jamais de secret en argument (14/10/2026).
    MariaDB se teste sans identifiant, Redis lit `REDISCLI_AUTH` dans le conteneur."""
    for etape in PARCOURS.etapes:
        for texte in (etape.verification or "", etape.check or ""):
            assert "__ALEA" not in texte, etape.etape_id


def test_deux_secrets_distincts_quand_la_recette_en_demande_deux():
    """Le mot de passe de l'utilisateur `app` n'est pas celui de root, et le
    jeton d'InfluxDB n'est pas son mot de passe administrateur."""
    from parcours.bases_de_donnees import _INFLUX_COMPOSE, _MARIADB_COMPOSE

    assert "MARIADB_ROOT_PASSWORD: __ALEA__" in _MARIADB_COMPOSE
    assert "MARIADB_PASSWORD: __ALEA_2__" in _MARIADB_COMPOSE
    assert "DOCKER_INFLUXDB_INIT_PASSWORD: __ALEA__" in _INFLUX_COMPOSE
    assert "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN: __ALEA_2__" in _INFLUX_COMPOSE
    moteur = DeroulementParcours(PARCOURS, None, _Config(), user="root", host="h")
    jetons = moteur._jetons("mariadb_deploiement")
    assert jetons["__ALEA__"] != jetons["__ALEA_2__"]

