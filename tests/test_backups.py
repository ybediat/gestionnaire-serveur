"""Tests de la brique 04 (Sauvegardes) — logique pure, sans widgets Qt.

Couvre : parsing du listing `find` (tri, catégories, tailles), génération des
noms de fichiers, construction des commandes (quoting), calcul d'ancienneté →
niveau de chip, logique de rétention, et le garde-fou `is_within_backup_dir`.

Importer `modules.backups` charge PySide6 mais n'instancie aucun widget.
"""
import os
from datetime import datetime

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
from modules.backups import (
    MOTEURS_AUTRE_BASE,
    BackupEntry,
    RegleRotation,
    age_days,
    all_filename,
    autre_base_filename,
    build_autre_base_dump_cmd,
    build_backup_integrity_cmd,
    build_find_cmd,
    build_influx_backup_cmd,
    build_influx_backup_stream_cmd,
    build_mariadb_dump_cmd,
    build_mariadb_dump_stream_cmd,
    build_mkdir_cmd,
    build_mongodump_cmd,
    build_mongodump_stream_cmd,
    build_nextcloud_tar_cmd,
    build_pg_dump_cmd,
    build_pg_dumpall_cmd,
    build_pg_dumpall_stream_cmd,
    build_psql_list_cmd,
    build_redis_dump_cmd,
    build_redis_dump_stream_cmd,
    build_rm_cmd,
    build_poll_size_cmd,
    build_stat_size_cmd,
    composante_autre_base,
    deviner_moteur_base,
    dump_filename,
    format_timestamp,
    group_entries_by_category,
    human_size,
    influx_filename,
    is_within_backup_dir,
    maria_filename,
    multi_download_targets,
    mongo_filename,
    most_recent_mtime,
    nextcloud_filename,
    parse_datnames,
    parse_find_listing,
    redis_filename,
    regles_rotation,
    rotation_a_supprimer,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


# ----------------------------------------------------------- parse_find_listing
_LISTING = (
    "1784341080.0|5242880|/srv/backups/postgres/listmonk_20260718-021800.dump\n"
    "1784340900.0|89128960|/srv/backups/postgres/nextcloud_20260718-021500.dump\n"
    "1783479600.0|2147483648|/srv/backups/nextcloud/nextcloud_20260708-030000.tar.gz\n"
)


def test_parse_listing_trie_du_plus_recent_au_plus_ancien():
    entries = parse_find_listing(_LISTING, "/srv/backups")
    mtimes = [e.mtime for e in entries]
    assert mtimes == sorted(mtimes, reverse=True)
    assert entries[0].filename == "listmonk_20260718-021800.dump"


def test_parse_listing_deduit_la_categorie_du_sous_dossier():
    entries = parse_find_listing(_LISTING, "/srv/backups")
    cats = {e.filename: e.category for e in entries}
    assert cats["listmonk_20260718-021800.dump"] == "postgres"
    assert cats["nextcloud_20260708-030000.tar.gz"] == "nextcloud"


def test_parse_listing_conserve_taille_et_chemin():
    entries = parse_find_listing(_LISTING, "/srv/backups")
    archive = next(e for e in entries if e.category == "nextcloud")
    assert archive.size == 2147483648
    assert archive.path == "/srv/backups/nextcloud/nextcloud_20260708-030000.tar.gz"


def test_telechargement_multiple_conserve_les_dossiers_de_source():
    """Deux sauvegardes homonymes ne doivent jamais s'écraser localement."""
    entries = [
        BackupEntry("site-a", "maria-all_20260912-030000.sql.gz", "/b/site-a/a", 2, 10),
        BackupEntry("site-b", "maria-all_20260912-030000.sql.gz", "/b/site-b/b", 1, 20),
    ]

    dossier = os.path.join("racine", "lot")
    targets = multi_download_targets(entries, dossier)

    assert targets == [
        (entries[0], os.path.join(dossier, "site-a", entries[0].filename)),
        (entries[1], os.path.join(dossier, "site-b", entries[1].filename)),
    ]


def test_parse_listing_ignore_les_lignes_malformees():
    listing = "pas|assez\n1784341080.0|5242880|/srv/backups/postgres/a.dump\nx|y|z\n"
    entries = parse_find_listing(listing, "/srv/backups")
    assert len(entries) == 1
    assert entries[0].filename == "a.dump"


def test_parse_listing_backup_dir_avec_slash_final():
    entries = parse_find_listing(_LISTING, "/srv/backups/")
    assert all(e.category in ("postgres", "nextcloud") for e in entries)


def test_parse_listing_fixture_reelle():
    with open(os.path.join(_FIXTURES, "find_backups.txt"), "r", encoding="utf-8") as fh:
        entries = parse_find_listing(fh.read(), "/srv/backups")
    assert len(entries) == 10
    assert {e.category for e in entries} == {"postgres", "nextcloud", "configuration",
                                             "coffre-rapatrie"}


# ------------------------------------------------------------------ human_size
def test_human_size_octets():
    assert human_size(512) == "512 o"


def test_human_size_mega():
    assert human_size(89128960) == "85,0 Mo"


def test_human_size_giga():
    assert human_size(2147483648) == "2,0 Go"


# ------------------------------------------------------------- noms de fichiers
def test_format_timestamp():
    dt = datetime(2026, 7, 18, 2, 15, 30)
    assert format_timestamp(dt) == "20260718-021530"


def test_dump_filename():
    assert dump_filename("nextcloud", "20260718-021530") == "nextcloud_20260718-021530.dump"


def test_all_filename():
    assert all_filename("20260718-021530") == "all_20260718-021530.sql.gz"


def test_nextcloud_filename():
    assert nextcloud_filename("20260718-021530") == "nextcloud_20260718-021530.tar.gz"


# ------------------------------------------------------- construction commandes
def test_build_mkdir_cmd_cree_les_deux_sous_dossiers():
    cmd = build_mkdir_cmd("/srv/backups")
    assert "/srv/backups/postgres" in cmd
    assert "/srv/backups/nextcloud" in cmd
    assert cmd.startswith("mkdir -p")


def test_build_find_cmd_sans_pipe_pour_garder_le_code_de_find():
    # Brique 73 : le code retour d'un pipeline est celui du DERNIER maillon.
    # Avec `| sort -rn`, un dossier refusé à `find` rendait un listing amputé
    # avec un code 0 — la liste passait pour complète. Le tri est de toute
    # façon refait par `parse_find_listing`.
    cmd = build_find_cmd("/srv/backups")
    assert "-printf" in cmd
    assert "|" not in cmd.replace("%T@|%s|%p", "")
    assert "sort" not in cmd


def test_build_find_cmd_elague_lost_found_avant_le_test_principal():
    # Disque ext4 formaté par l'appli : `lost+found` (root 700) faisait sortir
    # `find` en code 1 à chaque listing → liste jugée partielle, rotation
    # refusée. L'élagage doit précéder `-type f`, relié par `-o`.
    cmd = build_find_cmd("/mnt/sauvegardes")
    assert cmd == (
        "find /mnt/sauvegardes -maxdepth 2 -type d \\( -name lost+found -o -name coffre-hors-site \\) -prune -o "
        "-type f -printf '%T@|%s|%p\\n'"
    )
    assert "2>/dev/null" not in cmd   # un vrai dossier illisible reste signalé


def test_parse_find_listing_trie_du_plus_recent_au_plus_ancien():
    # C'est CE tri qui rend le `| sort -rn` inutile : sans lui, l'ordre
    # d'affichage de la page ne dépendrait plus que de celui de `find`.
    sortie = (
        "100.0|10|/srv/backups/nextcloud/a.tar.gz\n"
        "300.0|30|/srv/backups/nextcloud/c.tar.gz\n"
        "200.0|20|/srv/backups/nextcloud/b.tar.gz\n"
    )
    noms = [e.filename for e in parse_find_listing(sortie, "/srv/backups")]
    assert noms == ["c.tar.gz", "b.tar.gz", "a.tar.gz"]


def test_build_psql_list_cmd_utilise_le_conteneur():
    cmd = build_psql_list_cmd("postgres-db-1")
    assert "docker exec postgres-db-1" in cmd
    assert "SELECT datname" in cmd


def test_build_pg_dump_cmd_base_et_redirige():
    # shlex.quote ne guillemette pas un token sûr : « nextcloud » reste nu.
    cmd = build_pg_dump_cmd("pg", "nextcloud", "/srv/backups/postgres/nextcloud_x.dump")
    assert "pg_dump" in cmd
    assert "-Fc nextcloud" in cmd
    assert cmd.rstrip().endswith("> /srv/backups/postgres/nextcloud_x.dump")


def test_build_pg_dump_cmd_neutralise_un_nom_de_base_hostile():
    cmd = build_pg_dump_cmd("pg", "db; rm -rf /", "/srv/backups/postgres/x.dump")
    assert "'db; rm -rf /'" in cmd


def test_build_pg_dumpall_cmd_compresse():
    cmd = build_pg_dumpall_cmd("pg", "/srv/backups/postgres/all_x.sql.gz")
    assert "pg_dumpall" in cmd
    assert "| gzip >" in cmd


def test_build_pg_dumpall_cmd_auto_nettoyant():
    # Sans --clean --if-exists, un dump rejoué sur un cluster déjà peuplé
    # s'empile au lieu de remplacer (rôles/bases/tables « already exists »,
    # puis violations de FK et de contrainte d'unicité) — incident réel du
    # 25/08/2026 (test de restauration listmonk).
    cmd = build_pg_dumpall_cmd("pg", "/srv/backups/postgres/all_x.sql.gz")
    assert "--clean --if-exists" in cmd


def test_pg_env_mode_resout_dans_le_conteneur():
    # Le mot de passe vit dans l'environnement du conteneur : `$VAR` est résolu
    # par le shell du conteneur, rien ne transite par stdin ni par l'appli.
    cmd = build_pg_dump_cmd("pg", "app", "/srv/x.dump", user="admin",
                            password_env="POSTGRES_PASSWORD")
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in cmd
    assert "docker exec pg sh -lc" in cmd     # pas de -i : rien sur stdin
    assert "$(cat)" not in cmd


def test_pg_env_mode_sur_dumpall_et_liste():
    stream = build_pg_dumpall_stream_cmd("pg", user="admin",
                                         password_env="POSTGRES_PASSWORD")
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in stream
    liste = build_psql_list_cmd("pg", user="admin", password_env="POSTGRES_PASSWORD")
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in liste


def test_pg_env_mode_refuse_un_nom_hostile():
    # Le nom est inséré dans une commande shell du conteneur : format strict.
    with pytest.raises(ValueError):
        build_pg_dump_cmd("pg", "app", "/srv/x.dump", password_env='X"; rm -rf /')


def test_build_pg_dumpall_stream_sans_redirection():
    # Variante « flux seul » pour la brique 15 : le script auto compose son
    # pipeline lui-même afin de capturer le code retour de pg_dumpall.
    stream = build_pg_dumpall_stream_cmd("pg", user="admin", base="annuaire")
    assert "pg_dumpall -U admin -l annuaire" in stream
    assert "gzip" not in stream
    assert ">" not in stream
    # La commande complète capture aussi le code amont du pipeline.
    cmd = build_pg_dumpall_cmd("pg", "/srv/x.sql.gz", user="admin", base="annuaire")
    assert stream in cmd
    assert "| gzip > /srv/x.sql.gz" in cmd
    assert "echo $? > /srv/x.sql.gz.rc" in cmd
    assert 'test "$(cat /srv/x.sql.gz.rc 2>/dev/null)" = 0' in cmd
    assert "rm -f -- /srv/x.sql.gz.rc" in cmd


# --------------------------------------------- dump MariaDB (brique 48)
def test_build_mariadb_dump_cmd_all_databases_compresse():
    cmd = build_mariadb_dump_cmd("nextcloud-db", "/srv/backups/nextcloud/maria-all_x.sql.gz")
    assert "mariadb-dump -uroot --all-databases" in cmd
    assert "| gzip > /srv/backups/nextcloud/maria-all_x.sql.gz" in cmd


def test_build_mariadb_dump_cmd_resout_le_mot_de_passe_dans_le_conteneur():
    # Même patron que PGPASSWORD : $VAR résolu par le shell DU CONTENEUR,
    # jamais vu par l'appli, rien sur stdin.
    cmd = build_mariadb_dump_cmd("nextcloud-db", "/srv/x.sql.gz",
                                 password_env="MYSQL_ROOT_PASSWORD")
    assert 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"' in cmd
    assert "docker exec nextcloud-db sh -lc" in cmd
    assert "docker exec -i" not in cmd


def test_build_mariadb_dump_cmd_role_explicite():
    cmd = build_mariadb_dump_cmd("db", "/srv/x.sql.gz", user="backup", password_env="")
    assert "-ubackup" in cmd
    assert "MYSQL_PWD" not in cmd


def test_build_mariadb_dump_cmd_refuse_une_variable_hostile():
    with pytest.raises(ValueError):
        build_mariadb_dump_cmd("db", "/srv/x.sql.gz", password_env='X"; rm -rf /')


def test_build_mariadb_dump_stream_sans_redirection():
    # Variante « flux seul » pour la brique 15 : le script auto compose son
    # pipeline lui-même afin de capturer le code retour de mariadb-dump.
    stream = build_mariadb_dump_stream_cmd("nextcloud-db", password_env="MYSQL_ROOT_PASSWORD")
    assert "mariadb-dump -uroot --all-databases" in stream
    assert "gzip" not in stream
    assert ">" not in stream
    # La commande complète capture aussi le code amont du pipeline.
    cmd = build_mariadb_dump_cmd("nextcloud-db", "/srv/x.sql.gz", password_env="MYSQL_ROOT_PASSWORD")
    assert stream in cmd
    assert "| gzip > /srv/x.sql.gz" in cmd
    assert "echo $? > /srv/x.sql.gz.rc" in cmd
    assert "rm -f -- /srv/x.sql.gz.rc" in cmd


def test_controle_integrite_manuel_selon_format():
    assert build_backup_integrity_cmd("/srv/base.dump").startswith("pg_restore --list")
    archive = build_backup_integrity_cmd("/srv/app.tar.gz")
    assert "gzip -t" in archive and "tar tzf" in archive
    assert build_backup_integrity_cmd("/srv/all.sql.gz") == "gzip -t /srv/all.sql.gz"
    assert build_backup_integrity_cmd("/srv/inconnu.bin") == "test -s /srv/inconnu.bin"


# --------------------------------------------- dump MongoDB (brique 54)
def test_build_mongodump_cmd_archive_gzip():
    cmd = build_mongodump_cmd("mongodb-bdd", "/srv/backups/nextcloud/mongo-all_x.archive.gz")
    assert "mongodump --archive --gzip" in cmd
    assert "> /srv/backups/nextcloud/mongo-all_x.archive.gz" in cmd
    # Contrairement à mariadb-dump/pg_dumpall, --gzip compresse déjà : pas de
    # pipe externe vers `gzip`.
    assert "| gzip" not in cmd


def test_build_mongodump_cmd_resout_le_mot_de_passe_dans_le_conteneur():
    # mongodump n'a pas de mot de passe par variable d'environnement (contrairement
    # à PGPASSWORD/MYSQL_PWD) : $VAR est inséré comme référence dans l'argument
    # --password, résolue par le shell DU CONTENEUR, jamais vue par l'appli.
    cmd = build_mongodump_cmd("mongodb-bdd", "/srv/x.archive.gz",
                              password_env="MONGO_INITDB_ROOT_PASSWORD")
    assert '--password "$MONGO_INITDB_ROOT_PASSWORD"' in cmd
    assert "docker exec mongodb-bdd sh -lc" in cmd
    assert "docker exec -i" not in cmd


def test_build_mongodump_cmd_role_et_base_auth_explicites():
    cmd = build_mongodump_cmd("db", "/srv/x.archive.gz", user="backup",
                              password_env="", auth_db="backup")
    assert "--username backup" in cmd
    assert "--authenticationDatabase backup" in cmd
    assert "--password" not in cmd


def test_build_mongodump_cmd_refuse_une_variable_hostile():
    with pytest.raises(ValueError):
        build_mongodump_cmd("db", "/srv/x.archive.gz", password_env='X"; rm -rf /')


def test_build_mongodump_stream_sans_redirection():
    # Variante « flux seul » pour le script automatique (brique 15).
    stream = build_mongodump_stream_cmd("mongodb-bdd", password_env="MONGO_INITDB_ROOT_PASSWORD")
    assert "mongodump --archive --gzip" in stream
    assert ">" not in stream
    cmd = build_mongodump_cmd("mongodb-bdd", "/srv/x.archive.gz",
                              password_env="MONGO_INITDB_ROOT_PASSWORD")
    assert cmd == f"{stream} > /srv/x.archive.gz"


# ------------------------------------------------ dump Redis (brique 55)
def test_build_redis_dump_cmd_save_puis_gzip():
    cmd = build_redis_dump_cmd("redis-bdd", "/srv/backups/monapp/redis-dump_x.rdb.gz")
    assert "redis-cli SAVE" in cmd
    assert "gzip -c /data/dump.rdb" in cmd
    assert "> /srv/backups/monapp/redis-dump_x.rdb.gz" in cmd
    # Chaîné par && (pas de pipe externe) : gzip ne lit le fichier qu'après SAVE.
    assert "&&" in cmd
    assert "| gzip" not in cmd


def test_build_redis_dump_cmd_sans_authentification_par_defaut():
    # Cas par défaut de l'image officielle : pas de -a si mdp_env est vide.
    cmd = build_redis_dump_cmd("redis-bdd", "/srv/x.rdb.gz")
    assert "-a " not in cmd
    assert "docker exec redis-bdd sh -lc" in cmd


def test_build_redis_dump_cmd_resout_le_mot_de_passe_dans_le_conteneur():
    cmd = build_redis_dump_cmd("redis-bdd", "/srv/x.rdb.gz", password_env="REDIS_PASSWORD")
    assert '-a "$REDIS_PASSWORD" --no-auth-warning' in cmd
    assert "docker exec -i" not in cmd


def test_build_redis_dump_cmd_chemin_rdb_personnalise():
    cmd = build_redis_dump_cmd("redis-bdd", "/srv/x.rdb.gz", chemin_rdb="/data/custom.rdb")
    assert "gzip -c /data/custom.rdb" in cmd


def test_build_redis_dump_cmd_refuse_une_variable_hostile():
    with pytest.raises(ValueError):
        build_redis_dump_cmd("redis-bdd", "/srv/x.rdb.gz", password_env='X"; rm -rf /')


def test_build_redis_dump_stream_sans_redirection():
    stream = build_redis_dump_stream_cmd("redis-bdd", password_env="REDIS_PASSWORD")
    assert "redis-cli" in stream
    assert ">" not in stream.split("2>&1", 1)[1]
    cmd = build_redis_dump_cmd("redis-bdd", "/srv/x.rdb.gz", password_env="REDIS_PASSWORD")
    assert cmd == f"{stream} > /srv/x.rdb.gz"


# ------------------------------------------------ dump InfluxDB (brique 55)
def test_build_influx_backup_cmd_backup_puis_tar():
    cmd = build_influx_backup_cmd("influxdb-bdd", "/srv/backups/monapp/influx-backup_x.tar.gz")
    assert "influx backup" in cmd
    assert "tar czf -" in cmd
    assert "> /srv/backups/monapp/influx-backup_x.tar.gz" in cmd
    # Pas de pipe externe (comme l'archive de configuration) : le code retour
    # de la chaîne reste fiable.
    assert "| gzip" not in cmd
    assert "| tar" not in cmd


def test_build_influx_backup_cmd_resout_le_jeton_dans_le_conteneur():
    cmd = build_influx_backup_cmd("influxdb-bdd", "/srv/x.tar.gz",
                                  token_env="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN")
    assert '--token "$DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"' in cmd
    assert "docker exec -i" not in cmd


def test_build_influx_backup_cmd_nettoie_le_dossier_temporaire():
    cmd = build_influx_backup_cmd("influxdb-bdd", "/srv/x.tar.gz")
    assert "mktemp -d" in cmd
    assert 'rm -rf "$TMP"' in cmd


def test_build_influx_backup_cmd_refuse_une_variable_hostile():
    with pytest.raises(ValueError):
        build_influx_backup_cmd("influxdb-bdd", "/srv/x.tar.gz", token_env='X"; rm -rf /')


def test_build_influx_backup_stream_sans_redirection_finale():
    stream = build_influx_backup_stream_cmd("influxdb-bdd")
    cmd = build_influx_backup_cmd("influxdb-bdd", "/srv/x.tar.gz")
    assert cmd == f"{stream} > /srv/x.tar.gz"


# ------------------------------------- panneau générique « autre base » (brique 56)
def test_deviner_moteur_base_reconnait_chaque_image():
    assert deviner_moteur_base("mariadb:11") == "maria"
    assert deviner_moteur_base("mongo:8") == "mongo"
    assert deviner_moteur_base("redis:7") == "redis"
    assert deviner_moteur_base("influxdb:2") == "influx"


def test_deviner_moteur_base_ignore_la_casse():
    assert deviner_moteur_base("MongoDB:latest") == "mongo"


def test_deviner_moteur_base_image_inconnue_ou_vide():
    assert deviner_moteur_base("nginx:alpine") is None
    assert deviner_moteur_base("") is None
    # mysql n'est PAS mariadb : mariadb-dump n'existe pas forcément dans une
    # image mysql pure — mieux vaut ne rien suggérer qu'une fausse piste.
    assert deviner_moteur_base("mysql:8") is None


def test_composante_autre_base_chaque_moteur():
    assert composante_autre_base(
        SourceSauvegarde(id="x", libelle="x", base_maria=BaseMariaSpec(conteneur="db"))
    )[0] == "maria"
    assert composante_autre_base(
        SourceSauvegarde(id="x", libelle="x", base_mongo=BaseMongoSpec(conteneur="db"))
    )[0] == "mongo"
    assert composante_autre_base(
        SourceSauvegarde(id="x", libelle="x", base_redis=BaseRedisSpec(conteneur="db"))
    )[0] == "redis"
    assert composante_autre_base(
        SourceSauvegarde(id="x", libelle="x", base_influx=BaseInfluxSpec(conteneur="db"))
    )[0] == "influx"


def test_composante_autre_base_aucune():
    assert composante_autre_base(SourceSauvegarde(id="x", libelle="x")) == (None, None)


def test_build_autre_base_dump_cmd_dispatch_vers_le_bon_constructeur():
    maria = BaseMariaSpec(conteneur="db", user="root", mdp_env="MYSQL_ROOT_PASSWORD")
    assert (build_autre_base_dump_cmd("maria", maria, "/srv/x.sql.gz")
            == build_mariadb_dump_cmd("db", "/srv/x.sql.gz", user="root",
                                       password_env="MYSQL_ROOT_PASSWORD"))
    mongo = BaseMongoSpec(conteneur="db", user="admin",
                          mdp_env="MONGO_INITDB_ROOT_PASSWORD", auth_db="admin")
    assert (build_autre_base_dump_cmd("mongo", mongo, "/srv/x.archive.gz")
            == build_mongodump_cmd("db", "/srv/x.archive.gz", user="admin",
                                    password_env="MONGO_INITDB_ROOT_PASSWORD", auth_db="admin"))
    redis = BaseRedisSpec(conteneur="db", mdp_env="REDIS_PASSWORD", chemin_rdb="/data/dump.rdb")
    assert (build_autre_base_dump_cmd("redis", redis, "/srv/x.rdb.gz")
            == build_redis_dump_cmd("db", "/srv/x.rdb.gz", password_env="REDIS_PASSWORD",
                                     chemin_rdb="/data/dump.rdb"))
    influx = BaseInfluxSpec(conteneur="db", token_env="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN")
    assert (build_autre_base_dump_cmd("influx", influx, "/srv/x.tar.gz")
            == build_influx_backup_cmd("db", "/srv/x.tar.gz",
                                        token_env="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"))


def test_build_autre_base_dump_cmd_refuse_un_moteur_inconnu():
    with pytest.raises(ValueError):
        build_autre_base_dump_cmd("oracle", BaseMariaSpec(conteneur="db"), "/srv/x")


def test_autre_base_filename_dispatch():
    assert autre_base_filename("maria", "x") == maria_filename("x")
    assert autre_base_filename("mongo", "x") == mongo_filename("x")
    assert autre_base_filename("redis", "x") == redis_filename("x")
    assert autre_base_filename("influx", "x") == influx_filename("x")


def test_autre_base_filename_refuse_un_moteur_inconnu():
    with pytest.raises(ValueError):
        autre_base_filename("oracle", "x")


def test_moteurs_autre_base_cles_uniques_et_completes():
    cles = [m.cle for m in MOTEURS_AUTRE_BASE]
    assert cles == ["maria", "mongo", "redis", "influx"]
    assert len(set(cles)) == len(cles)


# ------------------------------------------------ compte Postgres (brique 11)
def test_build_pg_dump_role_explicite_sans_mot_de_passe():
    """Un rôle explicite passe par -U ; sans mot de passe, pas de wrapper stdin."""
    cmd = build_pg_dump_cmd("pg", "app", "/srv/backups/postgres/app.dump", user="backup")
    assert "-U backup" in cmd
    assert "POSTGRES_USER" not in cmd
    assert "docker exec -i" not in cmd
    assert "PGPASSWORD" not in cmd


def test_build_pg_dump_avec_mot_de_passe_lit_stdin_jamais_en_clair():
    """Avec mot de passe : docker exec -i + PGPASSWORD lu sur stdin ($(cat)).

    Le mot de passe n'est PAS un argument de la commande (il arrive par
    input_data) : la chaîne construite ne peut donc pas le divulguer.
    """
    cmd = build_pg_dump_cmd(
        "pg", "app", "/srv/backups/postgres/app.dump", user="backup", with_password=True
    )
    assert "docker exec -i pg" in cmd
    assert 'export PGPASSWORD="$(cat)"' in cmd
    assert "-U backup" in cmd
    assert cmd.rstrip().endswith("> /srv/backups/postgres/app.dump")


def test_build_pg_dumpall_avec_mot_de_passe():
    cmd = build_pg_dumpall_cmd("pg", "/srv/backups/postgres/all.sql.gz",
                               user="super", with_password=True)
    assert "docker exec -i pg" in cmd
    assert 'export PGPASSWORD="$(cat)"' in cmd
    assert "pg_dumpall -U super" in cmd
    assert "| gzip >" in cmd


def test_build_psql_list_avec_role_et_mot_de_passe():
    cmd = build_psql_list_cmd("pg", user="ro", with_password=True)
    assert "docker exec -i pg" in cmd
    assert 'export PGPASSWORD="$(cat)"' in cmd
    assert "psql -U ro" in cmd
    assert "SELECT datname" in cmd


def test_build_pg_dump_defaut_inchange():
    """Sans compte (défauts), la commande reste identique à l'historique."""
    cmd = build_pg_dump_cmd("pg", "nextcloud", "/srv/backups/postgres/nc.dump")
    assert '-U "${POSTGRES_USER:-postgres}"' in cmd
    assert "docker exec -i" not in cmd


def test_psql_list_se_connecte_a_une_base_existante():
    """Le rôle admin (sans base homonyme) doit se connecter via -d à une base réelle."""
    cmd = build_psql_list_cmd("postgres-metier", user="admin", with_password=True, base="postgres")
    assert "psql -U admin -d postgres" in cmd
    # Sans -d, psql viserait la base « admin » (inexistante) → l'erreur d'origine.


def test_psql_list_base_par_defaut_postgres():
    assert "-d postgres" in build_psql_list_cmd("pg")


def test_psql_list_base_personnalisee():
    cmd = build_psql_list_cmd("pg", user="admin", base="annuaire")
    assert "-d annuaire" in cmd


def test_pg_dumpall_precise_la_base_de_connexion():
    cmd = build_pg_dumpall_cmd("pg", "/srv/backups/postgres/all.sql.gz",
                               user="admin", base="postgres")
    assert "pg_dumpall -U admin -l postgres" in cmd


def test_build_nextcloud_tar_cmd_chemins_surs():
    # `tar czf` DANS le conteneur, sans pipe : le code retour reflète tar/docker
    # (l'ancien `tar cf - | gzip` renvoyait le code de gzip, aveugle aux échecs).
    cmd = build_nextcloud_tar_cmd("nc", ["config", "data"], "/srv/backups/nextcloud/x.tar.gz")
    assert "tar czf - -C /var/www/html config data" in cmd
    assert "| gzip" not in cmd
    assert cmd.rstrip().endswith("> /srv/backups/nextcloud/x.tar.gz")


def test_build_nextcloud_tar_cmd_quote_un_chemin_avec_espace():
    cmd = build_nextcloud_tar_cmd("nc", ["mon dossier"], "/srv/backups/nextcloud/x.tar.gz")
    assert "'mon dossier'" in cmd


def test_build_nextcloud_tar_cmd_base_personnalisee():
    """brique 44 (phase B) : `-C` n'est plus figé sur /var/www/html — un
    appelant qui passe `base` archive un conteneur qui ne suit pas le patron
    Nextcloud, avec ses propres chemins réels."""
    cmd = build_nextcloud_tar_cmd(
        "monapp", ["data"], "/srv/backups/monapp/x.tar.gz", base="/data"
    )
    assert "tar czf - -C /data data" in cmd


def test_build_nextcloud_tar_cmd_sans_base_garde_le_defaut_historique():
    # Un appelant qui NE passe PAS `base` (sauvegarde de sécurité avant
    # restauration, brique 20) doit produire EXACTEMENT la même commande
    # qu'avant cette brique — ces archives-là restent restaurables par le
    # chemin Nextcloud historique, inchangé.
    cmd = build_nextcloud_tar_cmd("nc", ["config", "data"], "/srv/backups/nextcloud/x.tar.gz")
    assert "-C /var/www/html" in cmd


def test_build_stat_et_rm():
    assert build_stat_size_cmd("/srv/backups/x") == "stat -c %s /srv/backups/x"
    assert build_poll_size_cmd("/srv/backups/mon jeu") == (
        "if [ -e '/srv/backups/mon jeu' ]; then "
        "stat -c %s '/srv/backups/mon jeu'; fi"
    )
    assert build_rm_cmd("/srv/backups/x") == "rm /srv/backups/x"


def test_parse_datnames():
    assert parse_datnames("nextcloud\nlistmonk\n\nglance\n") == ["nextcloud", "listmonk", "glance"]


def test_group_entries_by_category_regroupe_et_trie_par_plus_recente():
    entries = [
        BackupEntry("postgres", "ancien.dump", "/p/ancien", 100.0, 10),
        BackupEntry("nextcloud", "cloud.tar.gz", "/n/cloud", 200.0, 20),
        BackupEntry("postgres", "recent.dump", "/p/recent", 300.0, 30),
    ]

    groups = group_entries_by_category(entries)

    assert [category for category, _items in groups] == ["postgres", "nextcloud"]
    assert [item.filename for item in groups[0][1]] == ["recent.dump", "ancien.dump"]


def test_group_entries_by_category_vide():
    assert group_entries_by_category([]) == []


# ------------------------------------------------------ ancienneté / niveau chip
_NOW = datetime(2026, 7, 18, 12, 0, 0).timestamp()


def test_most_recent_mtime_prend_le_plus_grand():
    entries = [
        BackupEntry("postgres", "a", "/p/a", 100.0, 10),
        BackupEntry("postgres", "b", "/p/b", 200.0, 10),
        BackupEntry("nextcloud", "c", "/n/c", 50.0, 10),
    ]
    assert most_recent_mtime(entries, "postgres") == 200.0
    assert most_recent_mtime(entries, "inexistante") is None


def test_age_days_jamais_negatif():
    assert age_days(_NOW + 10_000, _NOW) == 0.0


# ---------------------------------------------------------------- regles_rotation
def _source(**kwargs) -> SourceSauvegarde:
    base = dict(id="nextcloud", libelle="Nextcloud")
    base.update(kwargs)
    return SourceSauvegarde(**base)


def test_regles_rotation_archive_seule():
    source = _source(
        retention_archive=3, archive=ArchiveSpec(conteneur="nextcloud")
    )
    regles = regles_rotation(source)
    assert regles == [RegleRotation("nextcloud_????????-??????.gsbackup", 3)]


def test_regles_rotation_base_seule():
    source = _source(
        id="metier", libelle="Métier", retention_base=6,
        base=BaseSpec(conteneur="pg", compte=""),
    )
    regles = regles_rotation(source)
    assert regles == [RegleRotation("metier_????????-??????.gsbackup", 6)]


def test_regles_rotation_les_deux():
    source = _source(
        retention_archive=2, retention_base=5,
        archive=ArchiveSpec(conteneur="nextcloud"),
        base=BaseSpec(conteneur="pg", compte=""),
    )
    regles = regles_rotation(source)
    assert regles == [RegleRotation("nextcloud_????????-??????.gsbackup", 5)]


def test_regles_rotation_base_maria_seule():
    source = _source(
        id="nextcloud", retention_base=3,
        base_maria=BaseMariaSpec(conteneur="nextcloud-db"),
    )
    assert regles_rotation(source) == [RegleRotation("nextcloud_????????-??????.gsbackup", 3)]


def test_regles_rotation_base_mongo_seule():
    source = _source(
        id="monapp", retention_base=4,
        base_mongo=BaseMongoSpec(conteneur="mongodb-bdd"),
    )
    assert regles_rotation(source) == [RegleRotation("monapp_????????-??????.gsbackup", 4)]


def test_regles_rotation_base_redis_seule():
    source = _source(
        id="monapp", retention_base=5,
        base_redis=BaseRedisSpec(conteneur="redis-bdd"),
    )
    assert regles_rotation(source) == [RegleRotation("monapp_????????-??????.gsbackup", 5)]


def test_regles_rotation_base_influx_seule():
    source = _source(
        id="monapp", retention_base=6,
        base_influx=BaseInfluxSpec(conteneur="influxdb-bdd"),
    )
    assert regles_rotation(source) == [RegleRotation("monapp_????????-??????.gsbackup", 6)]


def test_regles_rotation_archive_hote_compte_comme_archive():
    source = _source(
        id="configuration", libelle="Configuration", retention_archive=10,
        archive_hote=ArchiveHoteSpec(chemins=["/opt/stacks"], exclusions=["*/data"]),
    )
    assert regles_rotation(source) == [RegleRotation("configuration_????????-??????.gsbackup", 10)]


def test_regles_rotation_aucune_composante():
    assert regles_rotation(_source()) == []


def test_regles_rotation_plancher_a_un():
    source = _source(
        retention_archive=0, retention_base=0,
        archive=ArchiveSpec(conteneur="nextcloud"),
        base=BaseSpec(conteneur="pg", compte=""),
    )
    assert regles_rotation(source) == [RegleRotation("nextcloud_????????-??????.gsbackup", 1)]


# ------------------------------------------------------------- rotation_a_supprimer
def _fixture_entries() -> list[BackupEntry]:
    with open(os.path.join(_FIXTURES, "find_backups.txt"), "r", encoding="utf-8") as fh:
        return parse_find_listing(fh.read(), "/srv/backups")


def test_rotation_designe_les_archives_les_plus_anciennes():
    entries = [
        BackupEntry("nextcloud", f"nextcloud_2026090{jour}-030000.gsbackup",
                    f"/srv/backups/nextcloud/{jour}.gsbackup", jour, 100)
        for jour in (1, 2, 3)
    ]
    source = _source(retention_archive=2, archive=ArchiveSpec(conteneur="nextcloud"))
    a_supprimer = rotation_a_supprimer(entries, [source])
    assert [e.filename for e in a_supprimer] == ["nextcloud_20260901-030000.gsbackup"]


def test_rotation_ne_touche_pas_securite_ni_dumps_manuels():
    entries = _fixture_entries()
    # Source nextcloud (archives) ET une source postgres (dumps all_*.sql.gz).
    sources = [
        _source(retention_archive=2, archive=ArchiveSpec(conteneur="nextcloud")),
        _source(id="postgres", libelle="Postgres", retention_base=1,
                base=BaseSpec(conteneur="pg", compte="")),
    ]
    noms = {e.filename for e in rotation_a_supprimer(entries, sources)}
    # Jamais la sauvegarde de sécurité (hors motif)…
    assert "securite_20260101-020202_nextcloud.tar.gz" not in noms
    # …ni les dumps manuels <base>_*.dump de la catégorie postgres (motif all_*.sql.gz).
    assert not any(n.endswith(".dump") for n in noms)


def test_rotation_ignore_les_categories_sans_source():
    entries = _fixture_entries()
    # Seule la source nextcloud est déclarée : la catégorie « configuration »
    # (2 archives) n'est jamais désignée, faute de source correspondante.
    source = _source(retention_archive=2, archive=ArchiveSpec(conteneur="nextcloud"))
    a_supprimer = rotation_a_supprimer(entries, [source])
    assert all(e.category == "nextcloud" for e in a_supprimer)
    assert all("configuration" not in e.category for e in a_supprimer)


def test_rotation_vide_quand_respectee():
    entries = _fixture_entries()
    # Rétention assez large pour tout garder → rien à supprimer.
    source = _source(retention_archive=9, archive=ArchiveSpec(conteneur="nextcloud"))
    assert rotation_a_supprimer(entries, [source]) == []


# ------------------------------------------------------ is_within_backup_dir
def test_is_within_accepte_un_fichier_sous_le_dossier():
    assert is_within_backup_dir("/srv/backups/postgres/x.dump", "/srv/backups") is True


def test_is_within_refuse_hors_du_dossier():
    assert is_within_backup_dir("/etc/passwd", "/srv/backups") is False


def test_is_within_refuse_evasion_par_dotdot():
    assert is_within_backup_dir("/srv/backups/../etc/passwd", "/srv/backups") is False


def test_is_within_refuse_le_dossier_lui_meme():
    assert is_within_backup_dir("/srv/backups", "/srv/backups") is False


def test_is_within_refuse_chemin_relatif():
    assert is_within_backup_dir("postgres/x.dump", "/srv/backups") is False


# ---------------------------------------------- corrections du 29/09/2026
def test_controle_integrite_interrompu_ne_conclut_pas():
    # -1 = délai dépassé ou connexion perdue : le fichier n'a pas été jugé,
    # donc jamais proposé à la suppression.
    from modules.backups import controle_a_conclu

    assert controle_a_conclu(-1) is False
    assert controle_a_conclu(1) is True
    assert controle_a_conclu(2) is True
    assert controle_a_conclu(0) is True


def test_controle_integrite_delai_couvre_un_gros_fichier():
    # Le délai de run_async compte le silence : 60 s ne suffisent pas pour
    # relire une archive de plusieurs Go.
    from modules import backups

    assert backups._TIMEOUT_CONTROLE_INTEGRITE >= 3600


def test_copier_comptes_garde_tous_les_champs():
    from core.pg_accounts import PgAccount
    from modules.backups import copier_comptes

    comptes = [
        PgAccount("app", "Appli", "app_user", True, "appdb", "POSTGRES_PASSWORD"),
        PgAccount("local", "Local", "postgres"),
    ]
    copies = copier_comptes(comptes)
    assert copies == comptes
    assert copies[0].mdp_env == "POSTGRES_PASSWORD"
    # Copie de travail : modifier le dialogue ne touche pas la liste d'origine.
    copies[0].libelle = "Autre"
    assert comptes[0].libelle == "Appli"


def test_emporter_cree_le_point_de_montage_avec_sudo():
    # Le `build_mkdir_cmd` de ce module (sous-dossiers de backup_dir) masquait
    # celui de la page Disque : « Emporter » lançait un mkdir sans sudo dans /mnt.
    from modules import backups, disque

    assert backups.build_mkdir_point_montage_cmd is disque.build_mkdir_cmd
    assert backups.build_mkdir_point_montage_cmd("/mnt/transport") == (
        "sudo mkdir -p /mnt/transport"
    )
    # Le constructeur historique de la page, lui, ne change pas.
    assert backups.build_mkdir_cmd("/srv/backups").startswith("mkdir -p ")


def test_extraction_base64_rend_le_binaire_intact():
    import base64

    from modules.backups import build_extraction_base64_cmd, lire_extraction_base64

    cmd = build_extraction_base64_cmd("/srv/b/conf.tar.gz", "etc/cle.der")
    assert cmd.startswith("{ tar xzOf /srv/b/conf.tar.gz etc/cle.der; ")
    assert cmd.endswith("| base64 -w0")
    binaire = bytes(range(256))
    sortie = base64.b64encode(binaire).decode()
    assert lire_extraction_base64(0, sortie, "GS_RC=0\n") == (binaire, "")
    # Retours à la ligne éventuels tolérés.
    assert lire_extraction_base64(0, sortie[:10] + "\n" + sortie[10:], "GS_RC=0") == (
        binaire, "")


def test_extraction_base64_echec_de_tar_malgre_le_pipe():
    # Le code du pipeline est celui de base64 (0) : c'est le marqueur qui dit
    # que tar a échoué.
    from modules.backups import lire_extraction_base64

    contenu, erreur = lire_extraction_base64(
        0, "", "tar: etc/x: Not found in archive\nGS_RC=2\n"
    )
    assert contenu is None
    assert erreur == "tar: etc/x: Not found in archive"
    assert lire_extraction_base64(-1, "", "Timeout")[0] is None
    assert lire_extraction_base64(0, "!!pas du base64!!", "GS_RC=0")[0] is None


def test_extraction_base64_sans_marqueur_suit_le_code():
    from modules.backups import lire_extraction_base64

    assert lire_extraction_base64(0, "aGVsbG8=", "") == (b"hello", "")


def test_rotation_ne_touche_jamais_une_version_rapatriee_du_coffre():
    """Même quand sa source est déclarée (ouverture de la version) et que la
    rotation de cette source ne garde rien : seul l'utilisateur la supprime."""
    entries = [BackupEntry("coffre-rapatrie", f"coffre-app_202612{j:02d}-043000.gsbackup",
                           f"/srv/backups/coffre-rapatrie/coffre-app_202612{j:02d}-043000.gsbackup", j, 1)
               for j in range(1, 20)]
    source = SourceSauvegarde(
        id="coffre-app", libelle="App (coffre)", retention_archive=1, retention_base=1,
        archive=ArchiveSpec(conteneur="app", chemins="data", base="/"))
    assert rotation_a_supprimer(entries, [source]) == []



# --------------------------------------------------------------------------- #
#        Paquets complets / partiels (relecture du 21/12/2026)                #
# --------------------------------------------------------------------------- #
def test_paquet_complet_selon_la_source():
    from core.backup_sources import ArchiveSpec, BaseSpec
    from modules.backups import paquet_complet
    source = SourceSauvegarde(id="app", libelle="App",
                              archive=ArchiveSpec(conteneur="app", chemins="data"),
                              base=BaseSpec(conteneur="app-db", compte=""))
    fichiers = {"role": "fichiers", "format": "tar.gz"}
    base = {"role": "base", "format": "postgres-sql.gz"}
    assert paquet_complet(source, [fichiers, base])
    assert not paquet_complet(source, [base])
    assert not paquet_complet(source, [fichiers, {"role": "base", "format": "postgres-dump"}])


def test_fraicheur_ne_compte_que_les_paquets_complets():
    from modules.backups import BackupEntry, derniere_sauvegarde_complete, type_sauvegarde
    entrees = [
        BackupEntry("app", "app_20261221-043000.tar.gz", "/b/app/x", 300.0, 1),
        BackupEntry("app", "app_20261221-120000.partiel.gsbackup", "/b/app/y", 400.0, 1),
        BackupEntry("app", "app_20261220-043000.gsbackup", "/b/app/z", 200.0, 1),
    ]
    assert derniere_sauvegarde_complete(entrees, "app") == 200.0
    assert derniere_sauvegarde_complete(entrees[:2], "app") is None
    assert type_sauvegarde("app_20261221-120000.partiel.gsbackup", []) == "paquet"
