"""Tests de la brique 20 (restauration & test de restauration) — sans Qt.

Le test LE PLUS IMPORTANT du module : la garde `est_projet_test` /
`build_teardown_cmd` — `docker compose down -v` ne doit JAMAIS pouvoir viser
autre chose que le projet de test au préfixe dédié.

Importer `modules.restauration` charge PySide6 mais n'instancie aucun widget.
"""
from core.recharge_bases import tuyau_fiable
import io
import tarfile

import pytest

from core.backup_sources import (
    ArchiveHoteSpec,
    ArchiveSpec,
    BaseInfluxSpec,
    BaseMariaSpec,
    BaseMongoSpec,
    BaseRedisSpec,
    BaseSpec,
    SourceSauvegarde,
)
from modules.backups import BackupEntry
from modules.restauration import (
    PREFIXE_PROJET_TEST,
    base_du_dump,
    build_conteneur_running_cmd,
    build_extraire_stack_cmd,
    build_influx_isready_cmd,
    build_influx_load_cmd,
    build_lister_dossiers_stacks_cmd,
    build_liste_archive_cmd,
    build_lire_version_nextcloud_cmd,
    contenu_nextcloud_attendu,
    build_mariadb_isready_cmd,
    build_mariadb_load_cmd,
    build_mongo_bases_cmd,
    build_mongo_isready_cmd,
    build_mongo_load_cmd,
    build_pg_restore_cmd,
    build_psql_load_cmd,
    build_redis_dbsize_cmd,
    build_redis_isready_cmd,
    build_redis_load_cmd,
    build_redis_restart_cmd,
    build_restore_archive_cmd,
    build_restore_dump_reel_cmd,
    build_restore_dumpall_reel_cmd,
    build_restore_influx_reel_cmd,
    build_restore_maria_reel_cmd,
    build_restore_mongo_reel_cmd,
    build_restore_redis_reel_cmd,
    build_securite_cmd,
    build_start_conteneurs_cmd,
    build_stop_conteneurs_cmd,
    build_teardown_cmd,
    build_up_cmd,
    build_verif_integrite_cmd,
    checklist_fin_reconstruction,
    checklist_verification,
    chemin_sauvegarde_securite,
    conteneur_test,
    est_projet_test,
    extraire_archive_locale,
    generer_compose_test,
    generer_compose_test_influx,
    generer_compose_test_maria,
    generer_compose_test_mongo,
    generer_compose_test_redis,
    id_source_depuis_chemin,
    id_source_depuis_nom,
    lister_stacks_archive,
    meme_version_majeure,
    nom_projet_test,
    nom_sauvegarde_securite,
    parser_version_nextcloud,
    sources_a_restaurer,
    type_sauvegarde,
    verdict_test,
    verifier_contenu_archive,
    verifier_serveur_vide,
)

# Registre type d'une page réelle : la source Nextcloud historique (migrée
# depuis les anciennes clés de config, brique 17) + une source générique
# (ex. Vaultwarden) pour prouver que la restauration ne dépend plus du tout
# du mot « nextcloud » dans le code.
_SOURCES = [
    SourceSauvegarde(
        id="nextcloud", libelle="Nextcloud", maintenance="nextcloud_occ",
        archive=ArchiveSpec(conteneur="nextcloud_app", chemins="config data"),
    ),
    SourceSauvegarde(
        id="vaultwarden", libelle="Vaultwarden",
        archive=ArchiveSpec(conteneur="vaultwarden", chemins="data", base="/data"),
    ),
    SourceSauvegarde(
        id="configuration", libelle="Configuration du serveur",
        archive_hote=ArchiveHoteSpec(chemins=["/opt/stacks"], exclusions=["data"]),
    ),
    SourceSauvegarde(
        id="nextcloud-maria", libelle="Nextcloud (base MariaDB)",
        base_maria=BaseMariaSpec(conteneur="nextcloud-db"),
    ),
    SourceSauvegarde(
        id="app-mongo", libelle="Application (base MongoDB)",
        base_mongo=BaseMongoSpec(conteneur="mongodb-bdd"),
    ),
    SourceSauvegarde(
        id="app-redis", libelle="Application (base Redis)",
        base_redis=BaseRedisSpec(conteneur="redis-bdd"),
    ),
    SourceSauvegarde(
        id="app-influx", libelle="Application (base InfluxDB)",
        base_influx=BaseInfluxSpec(conteneur="influxdb-bdd"),
    ),
]


# ------------------------------------------------------------ type_sauvegarde
def test_type_sauvegarde_nommages_de_la_04():
    assert type_sauvegarde("all_20260719-030001.sql.gz", _SOURCES) == "dumpall"
    assert type_sauvegarde("maria-all_20260825-030001.sql.gz", _SOURCES) == "maria"
    assert type_sauvegarde("mongo-all_20260825-030001.archive.gz", _SOURCES) == "mongo"
    assert type_sauvegarde("redis-dump_20260825-030001.rdb.gz", _SOURCES) == "redis"
    assert type_sauvegarde("influx-backup_20260825-030001.tar.gz", _SOURCES) == "influx"
    assert type_sauvegarde("nextcloud_20260719-030001.dump", _SOURCES) == "dump"
    assert type_sauvegarde("listmonk_20260718-021800.dump", _SOURCES) == "dump"
    assert type_sauvegarde("nextcloud_20260708-030000.tar.gz", _SOURCES) == "archive"
    assert type_sauvegarde("configuration_20260718-021900.tar.gz", _SOURCES) == "archive_hote"


def test_type_sauvegarde_source_generique():
    # Une source SANS rapport avec Nextcloud (brique 44) est reconnue exactement
    # pareil : rien dans le code de la page ne doit connaître son nom.
    assert type_sauvegarde("vaultwarden_20260719-030001.tar.gz", _SOURCES) == "archive"


def test_type_sauvegarde_inconnu():
    assert type_sauvegarde("notes.txt", _SOURCES) == "inconnu"
    assert type_sauvegarde("all_.sql.gz", _SOURCES) == "inconnu"
    assert type_sauvegarde("truc_20260708-030000.tar.gz", _SOURCES) == "inconnu"
    # Préfixe qui suit le nommage mais dont la source a disparu du registre :
    # jamais de repli sur une config figée, mieux vaut « inconnu ».
    assert type_sauvegarde("supprimee_20260708-030000.tar.gz", _SOURCES) == "inconnu"


def test_id_source_depuis_nom():
    assert id_source_depuis_nom("nextcloud_20260708-030000.tar.gz") == "nextcloud"
    assert id_source_depuis_nom("vaultwarden_20260719-030001.tar.gz") == "vaultwarden"
    assert id_source_depuis_nom("all_20260719-030001.sql.gz") == ""
    assert id_source_depuis_nom("listmonk_20260718-021800.dump") == ""


def test_base_du_dump():
    assert base_du_dump("listmonk_20260718-021800.dump") == "listmonk"
    assert base_du_dump("ma_base_20260718-021800.dump") == "ma_base"
    assert base_du_dump("all_20260719-030001.sql.gz") == ""


# ------------------------------------------------------------------ intégrité
def test_verif_integrite_selon_type_et_quoting():
    chemin = "/srv/backups/postgres/base a_20260718-021800.dump"
    cmd = build_verif_integrite_cmd(chemin, "dump")
    assert cmd.startswith("pg_restore --list ")
    assert "'/srv/backups/postgres/base a_20260718-021800.dump'" in cmd
    assert cmd.endswith("> /dev/null")
    for type_ in ("dumpall", "archive", "archive_hote", "maria", "mongo", "redis", "influx"):
        cmd = build_verif_integrite_cmd("/srv/x.gz", type_)
        assert cmd == "gzip -t /srv/x.gz"


def test_liste_et_version_sans_extraction():
    assert build_liste_archive_cmd("/srv/a.tar.gz") == "tar tzf /srv/a.tar.gz"
    cmd = build_lire_version_nextcloud_cmd("/srv/a.tar.gz")
    # `-O` : lecture sur stdout, jamais d'extraction sur disque (rm -r interdit).
    assert cmd == "tar xzOf /srv/a.tar.gz config/config.php"


def test_verifier_contenu_archive():
    attendus = ["config/config.php", "data/"]
    ok, manquants = verifier_contenu_archive(
        "config/\nconfig/config.php\ndata/\ndata/yannis/files/a.txt\n", attendus
    )
    assert ok and manquants == []
    ok, manquants = verifier_contenu_archive("data/x\n", attendus)
    assert not ok and manquants == ["config/config.php"]
    ok, manquants = verifier_contenu_archive("config/config.php\n", attendus)
    assert not ok and manquants == ["data/"]


def test_contenu_nextcloud_selon_la_racine_de_l_archive():
    # Historique (base /var/www/html) : inchangé.
    historique = ArchiveSpec(conteneur="nextcloud_app", chemins="config data")
    assert contenu_nextcloud_attendu(historique) == (
        ["config/config.php", "data/"], "config/config.php")
    # Paquet du coffre (base /) : chemins complets.
    entier = ArchiveSpec(conteneur="nc", chemins="var/www/html", base="/")
    attendus, membre = contenu_nextcloud_attendu(entier)
    assert membre == "var/www/html/config/config.php" and "var/www/html" in attendus
    liste = "var/www/html/\nvar/www/html/config/config.php\nvar/www/html/data/a.txt\n"
    assert verifier_contenu_archive(liste, attendus) == (True, [])
    assert build_lire_version_nextcloud_cmd("/a.tar.gz", membre).endswith(" " + membre)
    separes = ArchiveSpec(conteneur="nc", chemins="var/www/html/data var/www/html/config", base="/")
    assert contenu_nextcloud_attendu(separes)[1] == "var/www/html/config/config.php"
    # Seul `data` est au coffre : pas de config.php à exiger.
    donnees = ArchiveSpec(conteneur="nc", chemins="var/www/html/data", base="/")
    assert contenu_nextcloud_attendu(donnees) == (["var/www/html/data"], "")


def test_verifier_contenu_archive_generique():
    # Une source SANS config.php (brique 44) attend juste SES chemins déclarés,
    # sous forme de dossier de premier niveau — pas le nommage Nextcloud.
    ok, manquants = verifier_contenu_archive("data/\ndata/db.sqlite3\n", ["data"])
    assert ok and manquants == []
    ok, manquants = verifier_contenu_archive("autrechose/x\n", ["data"])
    assert not ok and manquants == ["data"]


def test_parser_version_nextcloud():
    php = "$CONFIG = array (\n  'version' => '29.0.4.1',\n);"
    assert parser_version_nextcloud(php) == "29.0.4.1"
    assert parser_version_nextcloud('"version" => "28.0.1"') == "28.0.1"
    assert parser_version_nextcloud("pas de version ici") == ""
    assert parser_version_nextcloud("") == ""


def test_meme_version_majeure():
    assert meme_version_majeure("29.0.4.1", "29.0.9")
    assert not meme_version_majeure("28.0.1", "29.0.4")
    assert meme_version_majeure("", "29.0.4")   # inconnue → pas de fausse alerte


# --------------------------------------------- GARDE DE DÉMONTAGE (le test clé)
def test_est_projet_test_accepte_le_prefixe_dedie():
    assert est_projet_test(nom_projet_test("20260724-013900"))
    assert est_projet_test("gs-test-restauration-20260724-013900")


def test_est_projet_test_refuse_tout_le_reste():
    for nom in (
        "",
        "prod",
        "nextcloud",
        "gs-test-restauration",              # préfixe sans suffixe
        "mon-gs-test-restauration-2026",     # contient le préfixe sans commencer par lui
        "gs-test-restauration-2026; rm x",   # suffixe non [0-9-]
        "gs-test-restauratio-20260724",      # préfixe tronqué
    ):
        assert not est_projet_test(nom), nom


def test_teardown_refuse_hors_projet_test():
    for nom in ("", "prod", "nextcloud", "mon-gs-test-restauration-2026"):
        with pytest.raises(ValueError):
            build_teardown_cmd(nom)


def test_teardown_sur_projet_test():
    projet = nom_projet_test("20260724-013900")
    assert build_teardown_cmd(projet) == f"docker compose -p {projet} down -v"


# ------------------------------------------------------------ stack de test
def test_generer_compose_test_isolation():
    compose = generer_compose_test("postgres:16")
    assert "image: postgres:16" in compose
    assert "POSTGRES_HOST_AUTH_METHOD: trust" in compose
    # AUCUN port publié : le Postgres jetable n'est joignable que par docker exec.
    assert "ports" not in compose
    # Volume nommé du projet (préfixé par compose) — rien de commun avec la prod.
    assert "donnees:" in compose


def test_conteneur_et_up():
    projet = nom_projet_test("20260724-013900")
    assert conteneur_test(projet) == f"{projet}-postgres-1"
    assert conteneur_test(projet, "mariadb") == f"{projet}-mariadb-1"
    cmd = build_up_cmd(projet, "/home/admin/travail/compose.yaml")
    assert cmd == (f"docker compose -p {projet} -f /home/admin/travail/compose.yaml up -d")


# ------------------------------------------------------ MariaDB (brique 49)
def test_generer_compose_test_maria_isolation():
    compose = generer_compose_test_maria("mariadb:11")
    assert "image: mariadb:11" in compose
    assert "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD: '1'" in compose
    # Aucun mot de passe, aucun port publié — jumeau du bac à sable Postgres.
    assert "ports" not in compose
    assert "donnees:" in compose


def test_mariadb_isready_et_load():
    cont = conteneur_test(nom_projet_test("20260825-013900"), "mariadb")
    assert build_mariadb_isready_cmd(cont) == f"docker exec {cont} mariadb-admin ping -uroot --silent"
    cmd = build_mariadb_load_cmd("/srv/backups/nextcloud-maria/maria-all_20260825-030001.sql.gz", cont)
    assert cmd.startswith("gunzip -c ")
    assert f"docker exec -i {cont} mariadb -uroot" in cmd
    assert " | " in cmd


def test_restore_reel_maria():
    cmd = build_restore_maria_reel_cmd(
        "/srv/b/maria-all_x.sql.gz", "nextcloud-db", password_env="MYSQL_ROOT_PASSWORD",
    )
    # Seul le NOM de la variable figure dans la commande, jamais un secret.
    assert 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"' in cmd
    assert "gunzip -c /srv/b/maria-all_x.sql.gz" in cmd
    assert "docker exec -i nextcloud-db sh -lc" in cmd
    assert "mariadb -uroot" in cmd
    with pytest.raises(ValueError):
        build_restore_maria_reel_cmd("/f", "c", password_env="pas valide!")


# ------------------------------------------ Mongo/Redis/Influx (brique 58)
def test_generer_compose_test_mongo_isolation():
    compose = generer_compose_test_mongo("mongo:7")
    assert "image: mongo:7" in compose
    # Aucune variable d'authentification : bac à sable sans compte, jumeau
    # du `trust`/`MARIADB_ALLOW_EMPTY_ROOT_PASSWORD` des autres moteurs.
    assert "MONGO_INITDB" not in compose
    assert "ports" not in compose
    assert "donnees:" in compose


def test_generer_compose_test_redis_isolation():
    compose = generer_compose_test_redis("redis:7")
    assert "image: redis:7" in compose
    assert "requirepass" not in compose
    assert "ports" not in compose
    assert "donnees:" in compose


def test_generer_compose_test_influx_isolation():
    compose = generer_compose_test_influx("influxdb:2")
    assert "image: influxdb:2" in compose
    # Non provisionnée : `influx restore` s'y rejoue sans jeton.
    assert "DOCKER_INFLUXDB_INIT" not in compose
    assert "ports" not in compose
    assert "donnees:" in compose


def test_conteneur_test_mongo_redis_influx():
    projet = nom_projet_test("20260825-013900")
    assert conteneur_test(projet, "mongo") == f"{projet}-mongo-1"
    assert conteneur_test(projet, "redis") == f"{projet}-redis-1"
    assert conteneur_test(projet, "influx") == f"{projet}-influx-1"


def test_isready_mongo_redis_influx():
    cont = conteneur_test(nom_projet_test("20260825-013900"), "mongo")
    cmd = build_mongo_isready_cmd(cont)
    assert cmd == (f"docker exec {cont} mongosh --quiet --eval "
                   "\"db.adminCommand('ping').ok\"")
    assert build_redis_isready_cmd("redis-x") == "docker exec redis-x redis-cli ping"
    assert build_influx_isready_cmd("influx-x") == "docker exec influx-x influx ping"


def test_mongo_load_et_bases():
    cont = conteneur_test(nom_projet_test("20260825-013900"), "mongo")
    cmd = build_mongo_load_cmd(
        "/srv/backups/app-mongo/mongo-all_20260825-030001.archive.gz", cont
    )
    assert cmd == (
        f"docker exec -i {cont} mongorestore --archive --gzip < "
        "/srv/backups/app-mongo/mongo-all_20260825-030001.archive.gz"
    )
    assert build_mongo_bases_cmd(cont) == (
        f"docker exec {cont} mongosh --quiet --eval "
        "\"db.adminCommand('listDatabases').databases.length\""
    )


def test_restore_reel_mongo():
    cmd = build_restore_mongo_reel_cmd(
        "/srv/b/mongo-all_x.archive.gz", "mongodb-bdd",
        user="admin", password_env="MONGO_INITDB_ROOT_PASSWORD", auth_db="admin",
    )
    assert cmd.startswith("docker exec -i mongodb-bdd sh -lc")
    assert "mongorestore --archive --gzip --drop" in cmd
    assert "--username admin" in cmd
    # Seul le NOM de la variable figure dans la commande, jamais un secret.
    assert '--password "$MONGO_INITDB_ROOT_PASSWORD"' in cmd
    assert "--authenticationDatabase admin" in cmd
    assert cmd.endswith("< /srv/b/mongo-all_x.archive.gz")
    with pytest.raises(ValueError):
        build_restore_mongo_reel_cmd("/f", "c", password_env="pas valide!")


def test_redis_load_restart_dbsize():
    cont = conteneur_test(nom_projet_test("20260825-013900"), "redis")
    cmd = build_redis_load_cmd(
        "/srv/backups/app-redis/redis-dump_20260825-030001.rdb.gz", cont
    )
    assert cmd.startswith("gunzip -c ")
    assert f"docker exec -i {cont} sh -c" in cmd
    assert "cat > /data/dump.rdb" in cmd
    # Chemin RDB personnalisé (`chemin_rdb` de `BaseRedisSpec`).
    cmd2 = build_redis_load_cmd("/f.rdb.gz", cont, "/data/perso.rdb")
    assert "cat > /data/perso.rdb" in cmd2

    assert build_redis_restart_cmd(cont) == f"docker restart {cont}"

    assert build_redis_dbsize_cmd(cont) == f"docker exec {cont} redis-cli DBSIZE"
    cmd3 = build_redis_dbsize_cmd(cont, password_env="REDIS_PASSWORD")
    assert 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning DBSIZE' in cmd3
    with pytest.raises(ValueError):
        build_redis_dbsize_cmd(cont, password_env="pas valide!")


def test_restore_reel_redis_ecrase_le_meme_fichier_que_le_bac_a_sable():
    # PAS de restauration symétrique (brique 55/58) : même mécanisme des deux
    # côtés, `build_redis_restart_cmd` doit toujours suivre dans la séquence.
    cont = "redis-bdd"
    reel = build_restore_redis_reel_cmd("/srv/b/redis-dump_x.rdb.gz", cont)
    sable = build_redis_load_cmd("/srv/b/redis-dump_x.rdb.gz", cont)
    assert reel == sable


def test_influx_load_bac_a_sable():
    cont = conteneur_test(nom_projet_test("20260825-013900"), "influx")
    cmd = build_influx_load_cmd(
        "/srv/backups/app-influx/influx-backup_20260825-030001.tar.gz", cont
    )
    assert cmd.startswith(f"docker exec -i {cont} sh -lc")
    assert "tar xzf - -C" in cmd
    assert "influx restore \"$TMP\"" in cmd
    assert "--token" not in cmd    # bac à sable non provisionné : pas de jeton
    assert cmd.endswith("< /srv/backups/app-influx/influx-backup_20260825-030001.tar.gz")


def test_restore_reel_influx():
    cmd = build_restore_influx_reel_cmd(
        "/srv/b/influx-backup_x.tar.gz", "influxdb-bdd",
        token_env="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN",
    )
    assert cmd.startswith("docker exec -i influxdb-bdd sh -lc")
    assert "influx restore \"$TMP\" --token \"$DOCKER_INFLUXDB_INIT_ADMIN_TOKEN\"" in cmd
    assert cmd.endswith("< /srv/b/influx-backup_x.tar.gz")
    with pytest.raises(ValueError):
        build_restore_influx_reel_cmd("/f", "c", token_env="pas valide!")


def test_nom_sauvegarde_securite_mongo_redis_influx():
    assert nom_sauvegarde_securite("mongo", "x").endswith(".archive.gz")
    assert nom_sauvegarde_securite("redis", "x").endswith(".rdb.gz")
    assert nom_sauvegarde_securite("influx", "x").endswith(".tar.gz")


def test_verdict_test_detail_remplace_bases_tables():
    # Mongo/Redis/Influx n'ont pas la notion « base(s)/table(s) » de
    # Postgres/MariaDB : `detail` porte le libellé à la place.
    niveau, texte = verdict_test({
        "integrite": True, "restauration": True,
        "detail": "128 clé(s) restaurée(s) (redis-cli DBSIZE)", "erreurs": [],
    })
    assert niveau == "ok"
    assert "128 clé(s) restaurée(s)" in texte
    assert "base(s)" not in texte and "table(s)" not in texte


def test_commandes_de_chargement_bac_a_sable():
    cont = conteneur_test(nom_projet_test("20260724-013900"))
    cmd = build_psql_load_cmd("/srv/backups/postgres/all_20260719-030001.sql.gz", cont)
    assert cmd.startswith("gunzip -c ")
    assert f"docker exec -i {cont} psql -U postgres" in cmd
    cmd = build_pg_restore_cmd("/srv/b/listmonk_20260718-021800.dump", cont, "listmonk")
    # Redirection (pas de pipe) : le code retour est celui de pg_restore.
    assert "< /srv/b/listmonk_20260718-021800.dump" in cmd
    assert "--no-owner -d listmonk" in cmd
    assert " | " not in cmd


# ------------------------------------------------------- restauration réelle
def test_restore_reel_dump_clean_if_exists():
    cmd = build_restore_dump_reel_cmd("/srv/b/nc_20260718-021500.dump", "postgres_nextcloud",
                                      "nextcloud", user="nextcloud")
    assert "--clean --if-exists -d nextcloud" in cmd
    assert "-U nextcloud" in cmd
    assert "docker exec -i" in cmd
    assert "< /srv/b/nc_20260718-021500.dump" in cmd
    assert "pg_terminate_backend" in cmd
    assert "--exit-on-error" in cmd


def test_restore_reel_dumpall_et_env():
    cmd = build_restore_dumpall_reel_cmd("/srv/b/all_x.sql.gz", "postgres-metier",
                                         user="admin", password_env="POSTGRES_PASSWORD")
    # Seul le NOM de la variable figure dans la commande, jamais un secret.
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in cmd
    assert "gunzip -c /srv/b/all_x.sql.gz" in cmd
    assert "pg_terminate_backend" in cmd
    assert "ON_ERROR_STOP=1" in cmd
    # Le filtre ne cible QUE le rôle de connexion, pas tous les rôles du
    # cluster (plusieurs comptes Postgres possibles par source, brique 11) :
    # le nom du rôle est connu ici, donc figé dans la commande plutôt que
    # résolu côté conteneur.
    assert "role=admin;" in cmd
    assert "ROLE( IF (NOT )?EXISTS)?" in cmd
    with pytest.raises(ValueError):
        build_restore_dumpall_reel_cmd("/f", "c", password_env="pas valide!")


def test_restore_reel_dumpall_sans_role_connu():
    # Rôle non fourni (compte introuvable dans pg_accounts.json) : résolu
    # côté conteneur via le même repli que `_pg_user`, jamais deviné ici.
    cmd = build_restore_dumpall_reel_cmd("/srv/b/all_x.sql.gz", "postgres-metier")
    assert 'role="${POSTGRES_USER:-postgres}"' in cmd
    assert "ROLE( IF (NOT )?EXISTS)?" in cmd


def test_restore_reel_dumpall_role_format_inhabituel_non_filtre():
    # Un rôle qui ne ressemble pas à un identifiant simple (espace, guillemet)
    # n'est pas filtré du tout — pas de regex bâtie sur un nom non maîtrisé.
    cmd = build_restore_dumpall_reel_cmd("/srv/b/all_x.sql.gz", "postgres-metier",
                                         user='drôle "de" rôle')
    assert "sed -E" not in cmd
    assert "role=" not in cmd


def test_arret_clients_exclut_les_doublons_et_quote_les_noms():
    assert build_stop_conteneurs_cmd(["listmonk", "listmonk", "redis cache"]) == (
        "docker stop listmonk 'redis cache'"
    )
    assert build_start_conteneurs_cmd(["listmonk"]) == "docker start listmonk"
    assert build_stop_conteneurs_cmd([]) == ""


def test_restore_reel_archive():
    # La source historique « nextcloud » (base par défaut /var/www/html,
    # core/backup_sources.py::BASE_TAR_DEFAUT) doit produire EXACTEMENT la
    # même commande qu'avant la généralisation (brique 44, phase C).
    # Depuis la relecture bêta (M5) : un gunzip qui échoue en route fait
    # échouer la restauration (tuyau_fiable), au lieu d'être masqué par tar.
    cmd = build_restore_archive_cmd("/srv/b/nextcloud_x.tar.gz", "nextcloud", "/var/www/html")
    assert cmd == tuyau_fiable("gunzip -c /srv/b/nextcloud_x.tar.gz",
                               "docker exec -i nextcloud tar xf - -C /var/www/html")
    # Une source générique restaure dans SON conteneur, à SA base.
    cmd = build_restore_archive_cmd("/srv/b/vw_x.tar.gz", "vaultwarden", "/data")
    assert cmd == tuyau_fiable("gunzip -c /srv/b/vw_x.tar.gz",
                               "docker exec -i vaultwarden tar xf - -C /data")


def test_nom_sauvegarde_securite_hors_motifs_de_retention():
    assert nom_sauvegarde_securite("dumpall", "20260724-020000") == "securite_20260724-020000.sql.gz"
    assert nom_sauvegarde_securite("maria", "20260724-020000") == "securite_20260724-020000.sql.gz"
    assert nom_sauvegarde_securite("archive", "20260724-020000") == "securite_20260724-020000.tar.gz"
    # Ni all_*.sql.gz ni <id>_*.tar.gz : la rétention automatique ne l'efface pas.
    assert not nom_sauvegarde_securite("dumpall", "x").startswith("all_")


# ------------------------------ cible d'un dump : son DOSSIER (brique 73)
def test_id_source_depuis_chemin():
    # Le cas normal : `<destination>/<id>/<fichier>` — c'est la SEULE chose
    # qui relie un dump (dont le nom ne porte pas d'id) à sa source.
    assert id_source_depuis_chemin(
        "/mnt/sauvegardes/wordpress/maria-all_20260906-181809.sql.gz",
        "/mnt/sauvegardes",
    ) == "wordpress"
    # Fichier POSÉ dans la destination : rien ne dit d'où il vient → repli.
    assert id_source_depuis_chemin(
        "/mnt/sauvegardes/all_20260906-181809.sql.gz", "/mnt/sauvegardes"
    ) == ""
    # Hors de la destination, ou destination avec un / final : jamais d'id faux.
    assert id_source_depuis_chemin("/ailleurs/wordpress/x.sql.gz", "/mnt/sauvegardes") == ""
    assert id_source_depuis_chemin(
        "/mnt/sauvegardes/wordpress/x.sql.gz", "/mnt/sauvegardes/"
    ) == "wordpress"
    # Un préfixe de nom n'est pas un dossier (« /mnt/sauvegardes2 »).
    assert id_source_depuis_chemin("/mnt/sauvegardes2/wp/x.sql.gz", "/mnt/sauvegardes") == ""
    assert id_source_depuis_chemin("", "/mnt/sauvegardes") == ""


# ------------------------ sauvegarde de sécurité fiable (brique 73)
def test_securite_cree_le_dossier_et_relit_le_fichier():
    # Le trou constaté le 06/09/2026 : sans `mkdir -p`, la redirection
    # échouait sur « Aucun fichier ou dossier de ce nom ».
    cmd = build_securite_cmd(
        "docker exec wordpress tar czf - -C /var/www/html . > /d/wordpress/securite_x.tar.gz",
        "/d/wordpress/securite_x.tar.gz",
    )
    assert cmd.startswith("mkdir -p /d/wordpress && ")
    assert "gzip -t /d/wordpress/securite_x.tar.gz" in cmd
    # Un filet douteux est supprimé : les `securite_*` échappent à la rétention.
    assert "|| rm -f /d/wordpress/securite_x.tar.gz" in cmd
    assert cmd.endswith("exit $RC")
    # Pas de capture de code retour ici : la commande n'a pas de `| gzip`.
    assert ".rc" not in cmd


def test_securite_import_pc_reste_dans_la_zone_importee_inscriptible():
    chemin = chemin_sauvegarde_securite(
        "/mnt/sauvegardes", "nextcloud", "archive", "20260911-120000",
        import_path="/home/alice/.local/share/gestionnaire-serveur/restauration/imports/abc/nextcloud.tar.gz",
    )
    assert chemin == (
        "/home/alice/.local/share/gestionnaire-serveur/restauration/imports/abc/"
        "securite_20260911-120000.tar.gz"
    )


def test_type_paquet_unique_ne_depend_pas_du_registre_local():
    assert type_sauvegarde("nextcloud_20260911-120000.gsbackup", []) == "paquet"


def test_securite_serveur_reste_dans_la_destination_normale():
    assert chemin_sauvegarde_securite(
        "/mnt/sauvegardes", "nextcloud", "dumpall", "20260911-120000"
    ) == "/mnt/sauvegardes/nextcloud/securite_20260911-120000.sql.gz"


def test_securite_flux_capture_le_code_du_dump_pas_celui_de_gzip():
    # `dump | gzip > f` rend le code de gzip : un dump en échec passait pour
    # une sauvegarde de sécurité réussie, et la production était écrasée
    # derrière un filet vide. Même parade que le script de la brique 15.
    cmd = build_securite_cmd("docker exec pg pg_dumpall -U admin", "/d/pg/securite_x.sql.gz",
                             flux=True)
    assert "{ docker exec pg pg_dumpall -U admin; echo $? > /d/pg/securite_x.sql.gz.rc; }" in cmd
    assert "| gzip > /d/pg/securite_x.sql.gz" in cmd
    assert '[ "$(cat /d/pg/securite_x.sql.gz.rc 2>/dev/null)" = 0 ]' in cmd
    assert "gzip -t /d/pg/securite_x.sql.gz" in cmd
    # Le fichier temoin est nettoyé dans tous les cas, avant le verdict.
    assert "rm -f /d/pg/securite_x.sql.gz.rc;" in cmd


def test_securite_quote_les_chemins_a_espace():
    cmd = build_securite_cmd("dump", "/mnt/mes sauvegardes/wp/securite_x.sql.gz", flux=True)
    assert "mkdir -p '/mnt/mes sauvegardes/wp'" in cmd
    assert "'/mnt/mes sauvegardes/wp/securite_x.sql.gz'" in cmd


# ------------------------------------------------------------------- verdict
def test_verdict_test_succes():
    niveau, texte = verdict_test({"integrite": True, "restauration": True,
                                  "bases": 3, "tables": 214, "taille": "1.2 GB",
                                  "erreurs": []})
    assert niveau == "ok"
    assert "3 base(s)" in texte and "214 table(s)" in texte
    assert "pas la cohérence" in texte     # ce que le test NE prouve PAS


def test_verdict_test_archive_lecture_seule():
    niveau, texte = verdict_test({"integrite": True, "restauration": None, "erreurs": []})
    assert niveau == "ok"
    assert "ne monte pas l'application" in texte


def test_verdict_test_echecs():
    niveau, texte = verdict_test({"integrite": False, "erreurs": ["gzip: unexpected end"]})
    assert niveau == "danger" and "intégrité" in texte
    niveau, texte = verdict_test({"integrite": True, "restauration": False,
                                  "erreurs": ["psql: erreur"]})
    assert niveau == "danger" and "bac" in texte
    niveau, _ = verdict_test({"integrite": True, "restauration": True,
                              "erreurs": ["version illisible"]})
    assert niveau == "warning"


# ------------------------------------------------------------------ checklist
def test_checklist_contient_date_et_securite():
    lignes = checklist_verification("les-deux", "19/07/2026 03:00",
                                    "/mnt/backup/nextcloud/securite_x.tar.gz")
    texte = "\n".join(lignes)
    assert "19/07/2026 03:00" in texte
    assert "/mnt/backup/nextcloud/securite_x.tar.gz" in texte
    assert "NE SUPPRIME PAS" in texte
    assert "navigateur" in texte.lower()


def test_checklist_adaptee_a_la_cible():
    base = "\n".join(checklist_verification("base", "x", "/s"))
    assert "Seule la BASE" in base and "pas les fichiers" in base
    fichiers = "\n".join(checklist_verification("fichiers", "x", "/s"))
    assert "Seuls les FICHIERS" in fichiers and "pas la base" in fichiers
    les_deux = "\n".join(checklist_verification("les-deux", "x", "/s"))
    assert "Seule la BASE" not in les_deux and "Seuls les FICHIERS" not in les_deux


def test_checklist_previent_du_env_regenere():
    # Restaurer un dump sur une stack réinstallée remet les ANCIENS comptes
    # de la base face à un `.env` neuf : l'application ne peut plus se
    # connecter, et son message ne dit pas pourquoi (constaté le 06/09/2026).
    base = "\n".join(checklist_verification("base", "x", "/s"))
    assert "`.env`" in base and "connexion à la base" in base
    assert "Configuration" in base          # où retrouver l'ancien `.env`
    # Une restauration de FICHIERS seuls ne touche aucun compte de base.
    assert "`.env`" not in "\n".join(checklist_verification("fichiers", "x", "/s"))


def test_prefixe_projet_test_est_stable():
    # Le préfixe est un CONTRAT de sûreté : le changer casserait la garde.
    assert PREFIXE_PROJET_TEST == "gs-test-restauration-"


# --------------------------------------------- configuration (brique 49)
def test_extraire_archive_locale(tmp_path):
    # Archive fabriquée comme celle du serveur : chemins relatifs à `/`
    # (mêmes noms que produirait `build_archive_config_cmd`).
    source = tmp_path / "source"
    fichiers = {
        "opt/stacks/nextcloud/compose.yaml": "services: {}\n",
        "opt/stacks/nextcloud/.env": "POSTGRES_PASSWORD=x\n",
        "etc/fstab": "# fstab\n",
    }
    archive = tmp_path / "configuration_20260825-020000.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for rel, contenu in fichiers.items():
            chemin = source / rel
            chemin.parent.mkdir(parents=True, exist_ok=True)
            chemin.write_text(contenu, encoding="utf-8")
            tar.add(chemin, arcname=rel)

    dest = tmp_path / "deplie"
    dest.mkdir()
    noms = extraire_archive_locale(str(archive), str(dest))

    assert noms == sorted(fichiers)
    for rel, contenu in fichiers.items():
        assert (dest / rel).read_text(encoding="utf-8") == contenu


def test_extraire_archive_locale_refuse_les_chemins_dangereux(tmp_path):
    # `filter="data"` (stdlib) doit bloquer un membre hors de `dossier_dest` —
    # défense en profondeur même si l'archive vient de nous.
    archive = tmp_path / "hostile.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo(name="../evasion.txt")
        data = b"x"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))

    dest = tmp_path / "deplie"
    dest.mkdir()
    with pytest.raises(tarfile.TarError):
        extraire_archive_locale(str(archive), str(dest))
    assert not (tmp_path / "evasion.txt").exists()


# --------------------------------- reconstruction automatique (brique 52) ---
def test_lister_stacks_archive_ignore_les_chemins_systeme():
    listing = (
        "opt/stacks/nextcloud/compose.yaml\n"
        "opt/stacks/nextcloud/.env\n"
        "opt/stacks/listmonk/compose.yaml\n"
        "etc/ssh/sshd_config\n"
        "etc/fstab\n"
        "inventaire.txt\n"
    )
    assert lister_stacks_archive(listing, "opt/stacks") == ["listmonk", "nextcloud"]


def test_lister_stacks_archive_listing_vide():
    assert lister_stacks_archive("", "opt/stacks") == []


def test_build_lister_dossiers_stacks_cmd():
    cmd = build_lister_dossiers_stacks_cmd("/opt/stacks")
    assert cmd.startswith("find /opt/stacks -mindepth 1 -maxdepth 1 -type d")
    assert "-printf '%f\\n'" in cmd


def test_verifier_serveur_vide_accepte_un_serveur_vide():
    docker_ps = "CONTAINER ID   IMAGE\n"
    ok, raisons = verifier_serveur_vide(docker_ps, [], ["nextcloud", "listmonk"])
    assert ok is True
    assert raisons == []


def test_verifier_serveur_vide_refuse_un_conteneur_present():
    docker_ps = "CONTAINER ID   IMAGE\nabc123         nextcloud\n"
    ok, raisons = verifier_serveur_vide(docker_ps, [], ["nextcloud"])
    assert ok is False
    assert any("conteneur" in r for r in raisons)


def test_verifier_serveur_vide_refuse_un_dossier_deja_present():
    docker_ps = "CONTAINER ID   IMAGE\n"
    ok, raisons = verifier_serveur_vide(docker_ps, ["nextcloud"], ["nextcloud", "listmonk"])
    assert ok is False
    assert any("nextcloud" in r for r in raisons)


def test_build_extraire_stack_cmd():
    # `sudo` depuis la brique 74 : cette extraction écrit sous /opt/stacks, hors
    # de Docker, où les parcours écrivent en root (un `.env` y est en 0600).
    # Sans lui, la reconstruction automatique ne pouvait réussir que sur un
    # compte root — jamais sur le compte non-root du cas nominal.
    cmd = build_extraire_stack_cmd("/mnt/backup/configuration/c.tar.gz", "opt/stacks", "nextcloud")
    assert cmd == "sudo tar xzf /mnt/backup/configuration/c.tar.gz -C / opt/stacks/nextcloud"
    # `sudo` en TÊTE : c'est la seule forme que `preparer_sudo` sait réécrire
    # en `sudo -S -p ''`.
    assert cmd.startswith("sudo ")
    # Un seul membre nommé, jamais l'archive entière : rien ne peut sortir de
    # stacks_dir, et surtout pas un chemin système.
    assert cmd.endswith(" opt/stacks/nextcloud")
    sans = build_extraire_stack_cmd("/mnt/backup/configuration/c.tar.gz", "opt/stacks",
                                    "nextcloud", avec_sudo=False)
    assert sans == "tar xzf /mnt/backup/configuration/c.tar.gz -C / opt/stacks/nextcloud"


def test_build_conteneur_running_cmd():
    cmd = build_conteneur_running_cmd("nextcloud_app")
    assert "docker inspect -f '{{.State.Running}}' nextcloud_app" in cmd
    assert "= true" in cmd


def _entry_recon(category, filename, mtime=1000.0):
    return BackupEntry(category=category, filename=filename,
                       path=f"/mnt/backup/{category}/{filename}", mtime=mtime, size=100)


_SOURCES_RECON = [
    SourceSauvegarde(
        id="nextcloud", libelle="Nextcloud", maintenance="nextcloud_occ",
        archive=ArchiveSpec(conteneur="nextcloud_app", chemins="config data"),
    ),
    SourceSauvegarde(
        id="listmonk", libelle="listmonk",
        archive=ArchiveSpec(conteneur="listmonk", chemins="uploads", base="/listmonk"),
        base=BaseSpec(conteneur="listmonk-db"),
    ),
    SourceSauvegarde(
        id="configuration", libelle="Configuration du serveur",
        archive_hote=ArchiveHoteSpec(chemins=["/opt/stacks"], exclusions=["data"]),
    ),
    SourceSauvegarde(
        id="app-mongo", libelle="Application (base MongoDB)",
        base_mongo=BaseMongoSpec(conteneur="mongodb-bdd"),
    ),
    SourceSauvegarde(
        id="app-redis", libelle="Application (base Redis)",
        base_redis=BaseRedisSpec(conteneur="redis-bdd"),
    ),
    SourceSauvegarde(
        id="app-influx", libelle="Application (base InfluxDB)",
        base_influx=BaseInfluxSpec(conteneur="influxdb-bdd"),
    ),
]


def test_sources_a_restaurer_prend_le_plus_recent_par_composante():
    entries = [
        _entry_recon("nextcloud", "nextcloud_20260101-000000.tar.gz", mtime=100),
        _entry_recon("nextcloud", "nextcloud_20260201-000000.tar.gz", mtime=200),
        _entry_recon("listmonk", "listmonk_20260101-000000.tar.gz", mtime=100),
        _entry_recon("listmonk", "all_20260201-000000.sql.gz", mtime=200),
        _entry_recon("configuration", "configuration_20260201-000000.tar.gz", mtime=200),
    ]
    plan = sources_a_restaurer(_SOURCES_RECON, entries)
    par_id = {item["source"].id: item for item in plan}
    # La source « configuration » elle-même n'est jamais dans le plan : elle
    # n'est pas restaurée par cette brique, elle en est l'ORIGINE.
    assert "configuration" not in par_id
    assert par_id["nextcloud"]["archive"].filename == "nextcloud_20260201-000000.tar.gz"
    assert par_id["listmonk"]["archive"].filename == "listmonk_20260101-000000.tar.gz"
    assert par_id["listmonk"]["base"].filename == "all_20260201-000000.sql.gz"


def test_sources_a_restaurer_mongo_redis_influx():
    # Jumeau du test ci-dessus pour les trois moteurs de la brique 58 : le
    # plan de reconstruction automatique (brique 52) doit les trouver, pas
    # seulement Postgres/MariaDB/archive.
    entries = [
        _entry_recon("app-mongo", "mongo-all_20260201-000000.archive.gz", mtime=200),
        _entry_recon("app-redis", "redis-dump_20260201-000000.rdb.gz", mtime=200),
        _entry_recon("app-influx", "influx-backup_20260201-000000.tar.gz", mtime=200),
    ]
    plan = sources_a_restaurer(_SOURCES_RECON, entries)
    par_id = {item["source"].id: item for item in plan}
    assert par_id["app-mongo"]["base_mongo"].filename == "mongo-all_20260201-000000.archive.gz"
    assert par_id["app-redis"]["base_redis"].filename == "redis-dump_20260201-000000.rdb.gz"
    assert par_id["app-influx"]["base_influx"].filename == "influx-backup_20260201-000000.tar.gz"


def test_sources_a_restaurer_ignore_une_source_sans_fichier():
    assert sources_a_restaurer(_SOURCES_RECON, []) == []


def test_checklist_fin_reconstruction_rappelle_lautomatisation():
    lignes = "\n".join(checklist_fin_reconstruction([
        {"id": "nextcloud", "libelle": "Nextcloud", "ok": True, "date_sauvegarde": "24/08/2026"},
    ]))
    assert "Automatisation" in lignes
    assert "24/08/2026" in lignes


def test_checklist_fin_reconstruction_separe_succes_et_echecs():
    lignes = checklist_fin_reconstruction([
        {"id": "a", "libelle": "A", "ok": True, "date_sauvegarde": "01/01/2026"},
        {"id": "b", "libelle": "B", "ok": False, "erreur": "conteneur introuvable"},
    ])
    texte = "\n".join(lignes)
    assert "A : restauré" in texte
    assert "B : NON restauré — conteneur introuvable" in texte


def test_checklist_fin_reconstruction_liste_vide():
    assert "aucune application" in "\n".join(checklist_fin_reconstruction([])).lower()


def test_reconstruction_ignore_les_versions_du_coffre():
    """Ouvertes ou importées, elles visent les mêmes conteneurs que la
    sauvegarde ordinaire et passeraient par-dessus (relecture du 21/12/2026)."""
    coffre = SourceSauvegarde(id="coffre-nextcloud", libelle="Nextcloud (coffre)",
                              archive=ArchiveSpec(conteneur="nextcloud_app", chemins="config data"))
    plan = sources_a_restaurer([*_SOURCES_RECON, coffre], [
        _entry_recon("nextcloud", "nextcloud_20260201-000000.tar.gz", mtime=200),
        _entry_recon("coffre-nextcloud", "coffre-nextcloud_20260101-000000.tar.gz", mtime=100)])
    assert [item["source"].id for item in plan] == ["nextcloud"]
