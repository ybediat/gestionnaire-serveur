"""Tests de la brique 15 (Sauvegardes automatiques), révisée par la brique 17.

Couvre : expression cron, injection/retrait du bloc de crontab (idempotence +
préservation des autres lignes), génération du script MULTI-SOURCES (un bloc
par source : maintenance → archive → dump → off, rétentions PAR COMPOSANTE,
contrôle de montage, verrou, rotation du journal, codes retour fiables,
refus des comptes « coffre seulement », JAMAIS de secret ni de commande
interdite), et parsing tolérant du statut.

Importer `modules.planificateur` charge PySide6 mais n'instancie aucun widget.
"""
import pytest

from core.backup_config import EXCLUSIONS_DEFAUT, chemins_defaut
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
from core.pg_accounts import PgAccount
from modules.planificateur import (
    MARQUEUR,
    Statut,
    bloc_present,
    expression_cron,
    generer_script,
    horodatage_statut,
    injecter_bloc,
    parser_statut,
    refus_compte_auto,
    retirer_bloc,
    build_lire_script_cmd,
    script_a_jour,
)


class _FakeConfig:
    """Config minimale (juste `.get`) pour `generer_script` (commandes occ)."""

    def __init__(self, **values):
        self._values = {
            "nextcloud_container": "nextcloud",
            "auto_backup_days": "1,4",
            "auto_backup_hour": 3,
            "auto_backup_minute": 0,
        }
        self._values.update(values)

    def get(self, key):
        return self._values[key]


class _Dest:
    """Vue minimale d'une destination (dir + éventuel check_cmd)."""

    def __init__(self, directory, check_cmd=None):
        self.dir = directory
        self.check_cmd = check_cmd
        self.avert = None


def _source_nextcloud(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="nextcloud", libelle="Nextcloud", auto=True,
        retention_archive=2, retention_base=2, maintenance="nextcloud_occ",
        archive=ArchiveSpec(conteneur="nextcloud", chemins="config data"),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


def _source_postgres(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="postgres", libelle="Postgres", auto=True,
        retention_archive=2, retention_base=2,
        base=BaseSpec(conteneur="postgres", compte=""),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


def _source_maria(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="nextcloud", libelle="Nextcloud", auto=True,
        retention_archive=2, retention_base=2,
        base_maria=BaseMariaSpec(conteneur="nextcloud-db", user="root",
                                 mdp_env="MYSQL_ROOT_PASSWORD"),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


def _source_mongo(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="monapp", libelle="Mon appli", auto=True,
        retention_archive=2, retention_base=2,
        base_mongo=BaseMongoSpec(conteneur="mongodb-bdd", user="admin",
                                 mdp_env="MONGO_INITDB_ROOT_PASSWORD", auth_db="admin"),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


def _source_redis(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="monapp", libelle="Mon appli", auto=True,
        retention_archive=2, retention_base=2,
        base_redis=BaseRedisSpec(conteneur="redis-bdd", mdp_env="REDIS_PASSWORD",
                                 chemin_rdb="/data/dump.rdb"),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


def _source_influx(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="monapp", libelle="Mon appli", auto=True,
        retention_archive=2, retention_base=2,
        base_influx=BaseInfluxSpec(conteneur="influxdb-bdd",
                                   token_env="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


# --------------------------------------------------------------- expression cron
def test_expression_cron_simple():
    assert expression_cron(0, 3, "1,4") == "0 3 * * 1,4"


def test_expression_cron_liste_et_un_seul_jour():
    assert expression_cron(30, 22, [6]) == "30 22 * * 6"


def test_expression_cron_aucun_jour_donne_etoile():
    assert expression_cron(0, 3, []) == "0 3 * * *"
    assert expression_cron(0, 3, "") == "0 3 * * *"


def test_expression_cron_deduplique_et_trie():
    assert expression_cron(5, 1, "4,1,4") == "5 1 * * 1,4"


# --------------------------------------------------------------- bloc de crontab
_CRONTAB_UTILISATEUR = (
    "# ménage mensuel\n"
    "0 5 1 * * /home/admin/scripts/menage.sh\n"
    "@reboot /home/admin/scripts/demarrage.sh\n"
)
_LIGNE = "0 3 * * 1,4 /home/admin/.local/share/gestionnaire-serveur/sauvegarde.sh >> log 2>&1"


def test_injecter_ajoute_quand_absent_et_preserve_les_lignes():
    resultat = injecter_bloc(_CRONTAB_UTILISATEUR, _LIGNE, MARQUEUR)
    # Les lignes de l'utilisateur sont toutes préservées.
    assert "0 5 1 * * /home/admin/scripts/menage.sh" in resultat
    assert "@reboot /home/admin/scripts/demarrage.sh" in resultat
    # Le bloc géré est présent, avec la ligne cron.
    assert bloc_present(resultat, MARQUEUR)
    assert _LIGNE in resultat
    assert f"# >>> {MARQUEUR} >>>" in resultat
    assert f"# <<< {MARQUEUR} <<<" in resultat


def test_injecter_remplace_sans_dupliquer():
    une_fois = injecter_bloc(_CRONTAB_UTILISATEUR, _LIGNE, MARQUEUR)
    autre_ligne = "15 4 * * 0 /home/admin/.local/share/gestionnaire-serveur/sauvegarde.sh >> log 2>&1"
    deux_fois = injecter_bloc(une_fois, autre_ligne, MARQUEUR)
    # Un seul bloc (pas de doublon de marqueur).
    assert deux_fois.count(f"# >>> {MARQUEUR} >>>") == 1
    assert deux_fois.count(f"# <<< {MARQUEUR} <<<") == 1
    # La nouvelle ligne remplace l'ancienne.
    assert autre_ligne in deux_fois
    assert _LIGNE not in deux_fois
    # Les lignes utilisateur sont toujours là.
    assert "0 5 1 * * /home/admin/scripts/menage.sh" in deux_fois


def test_retirer_enleve_le_bloc_et_garde_le_reste():
    avec = injecter_bloc(_CRONTAB_UTILISATEUR, _LIGNE, MARQUEUR)
    sans = retirer_bloc(avec, MARQUEUR)
    assert not bloc_present(sans, MARQUEUR)
    assert _LIGNE not in sans
    assert f"# >>> {MARQUEUR} >>>" not in sans
    # Les lignes de l'utilisateur survivent.
    assert "0 5 1 * * /home/admin/scripts/menage.sh" in sans
    assert "@reboot /home/admin/scripts/demarrage.sh" in sans


def test_retirer_sur_crontab_vide_ou_sans_bloc():
    assert retirer_bloc("", MARQUEUR) == ""
    # Une crontab sans notre bloc est rendue inchangée (à la normalisation près).
    inchange = retirer_bloc(_CRONTAB_UTILISATEUR, MARQUEUR)
    assert "menage.sh" in inchange
    assert not bloc_present(inchange, MARQUEUR)


def test_bloc_present():
    assert not bloc_present(_CRONTAB_UTILISATEUR, MARQUEUR)
    assert bloc_present(injecter_bloc("", _LIGNE, MARQUEUR), MARQUEUR)


# --------------------------------------------------------------- génération script
def test_generer_script_structure_nextcloud():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud()], [])
    assert script.startswith("#!/bin/sh")
    assert "set -u" in script
    # Contrôle du montage (fallback mountpoint sur la destination).
    assert "mountpoint -q /mnt/backup" in script
    # Maintenance rétablie par trap.
    assert "trap finish EXIT" in script
    assert "maintenance:mode --off" in script
    assert "maintenance:mode --on" in script
    # Archive + rétention + statut : chemins et motifs IDENTIQUES à l'existant.
    assert "tar czf -" in script
    assert 'DIR_1="$DEST/nextcloud"' in script
    assert 'ARC_DEST_1="$DIR_1/nextcloud_${TS}.tar.gz"' in script
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup" 2' in script


def test_generer_script_publie_un_manifeste_portable_apres_validation():
    script = generer_script(
        _FakeConfig(host="serveur-exemple"), _Dest("/mnt/backup"),
        [_source_nextcloud()], [],
    )

    assert 'SHA_NAME_1="nextcloud_${TS}.sha256"' in script
    assert 'MANIFEST_NAME_1="nextcloud_${TS}.backup.json"' in script
    assert 'if [ "$CODE_ARC_1" = 0 ]; then' in script
    assert 'sha256sum -- "nextcloud_${TS}.tar.gz"' in script
    assert '"format": "gestionnaire-backup"' in script
    assert '"serveur_origine": "serveur-exemple"' in script
    assert 'sed "s/__GS_TS__/$TS/g"' in script
    assert ".backup.json.part" not in script
    assert 'BUNDLE_NAME_1="nextcloud_${TS}.gsbackup"' in script
    assert 'tar -cf ".$BUNDLE_NAME_1.part"' in script
    assert 'tar -tf ".$BUNDLE_NAME_1.part"' in script
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup"' in script
    assert "derniere.json" in script
    assert "printf" in script


def test_generer_script_aucune_commande_interdite_ni_postgres():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud()], [])
    # Aucune source avec base : aucun pg_dump* dans le script.
    assert "pg_dump" not in script
    assert "pg_dumpall" not in script
    # Commandes interdites (voir CLAUDE.md).
    assert "rm -r" not in script
    assert "prune" not in script


def test_generer_script_respecte_check_cmd_de_la_destination():
    check = "mountpoint -q '/mnt/sauvegardes'"
    script = generer_script(_FakeConfig(), _Dest("/mnt/sauvegardes", check_cmd=check),
                            [_source_nextcloud()], [])
    assert check in script


def test_generer_script_ignore_les_sources_decochees():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud(auto=False), _source_postgres(auto=False)], [])
    assert "tar czf -" not in script
    assert "pg_dumpall" not in script
    assert "retention" not in script
    # Le contrôle de montage et l'écriture du statut restent présents.
    assert "mountpoint -q /mnt/backup" in script
    assert "derniere.json" in script


def test_generer_script_retentions_par_composante():
    source = _source_nextcloud(retention_archive=5, retention_base=9)
    source.base = BaseSpec(conteneur="postgres_nextcloud", compte="")
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
    # Un paquet par source : la valeur la plus protectrice devient sa rétention.
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup" 9' in script


def test_generer_script_retention_suit_regles_rotation():
    """Anti-divergence (brique 36) : chaque ligne `retention` du script reprend
    EXACTEMENT un couple (motif, garder) de `regles_rotation` — même vérité que
    le geste manuel. Rétentions non par défaut pour que le test morde."""
    from modules.backups import regles_rotation

    nc = _source_nextcloud(retention_archive=7, retention_base=3)
    nc.base = BaseSpec(conteneur="postgres_nextcloud", compte="")
    metier = _source_postgres(id="metier", libelle="Métier", retention_base=4)
    sources = [nc, metier]
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), sources, [])
    for n, source in enumerate([s for s in sources if s.auto], start=1):
        for regle in regles_rotation(source):
            assert f'retention "$DIR_{n}" "{regle.motif}" {regle.garder}' in script
    # Les valeurs non-défaut sont bien présentes (sinon le test ne mordrait pas).
    assert '"nextcloud_????????-??????.gsbackup" 7' in script
    assert '"metier_????????-??????.gsbackup" 4' in script


# ------------------------------------------------- Postgres (comptes brique 11)
def test_generer_script_postgres_seul():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_postgres()], [])
    # Dump global avec le rôle par défaut du conteneur (aucun compte choisi).
    assert "pg_dumpall" in script
    assert '-U "${POSTGRES_USER:-postgres}"' in script
    assert 'PG_DEST_1="$DIR_1/all_${TS}.sql.gz"' in script
    assert 'retention "$DIR_1" "postgres_????????-??????.gsbackup" 2' in script
    # Sans archive : ni tar, ni bascule en maintenance.
    assert "tar czf -" not in script
    assert "maintenance:mode --on" not in script


def test_generer_script_ordre_maintenance_archive_dump_off_par_source():
    source = _source_nextcloud()
    source.base = BaseSpec(conteneur="postgres_nextcloud", compte="")
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
    pos_on = script.index("maintenance:mode --on")
    pos_tar = script.index("tar czf -")
    pos_pg = script.index("pg_dumpall")
    pos_off = script.index("maintenance_off", pos_pg)
    # Archive puis dump DANS la fenêtre de maintenance : fichiers et base cohérents.
    assert pos_on < pos_tar < pos_pg < pos_off


def test_generer_script_multi_sources_blocs_independants():
    comptes = [PgAccount(id="admin-metier", libelle="Métier", user="admin",
                         requiert_mdp=True, mdp_env="POSTGRES_PASSWORD")]
    metier = SourceSauvegarde(
        id="metier", libelle="Logiciel métier", auto=True, retention_base=6,
        base=BaseSpec(conteneur="postgres-metier", compte="admin-metier"),
    )
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud(), metier], comptes)
    # Un sous-dossier et des variables PAR SOURCE.
    assert 'DIR_1="$DEST/nextcloud"' in script
    assert 'DIR_2="$DEST/metier"' in script
    assert "CODE_ARC_1" in script and "CODE_PG_2" in script
    # La maintenance Nextcloud est REFERMÉE avant le bloc métier.
    pos_off = script.index("maintenance_off", script.index("tar czf -"))
    assert pos_off < script.index('DIR_2="$DEST/metier"')
    # Rétentions propres à chaque source.
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup" 2' in script
    assert 'retention "$DIR_2" "metier_????????-??????.gsbackup" 6' in script
    # Le conteneur et le compte viennent de la SOURCE, pas de la config globale.
    assert "postgres-metier" in script
    assert "-U admin" in script


def test_generer_script_pg_compte_explicite():
    comptes = [PgAccount(id="sauv", libelle="Sauvegarde", user="sauvegardeur",
                         requiert_mdp=False, base_connexion="annuaire")]
    source = _source_postgres(base=BaseSpec(conteneur="postgres", compte="sauv"))
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], comptes)
    assert "-U sauvegardeur" in script
    assert "-l annuaire" in script


def test_generer_script_refuse_compte_a_mot_de_passe():
    comptes = [PgAccount(id="admin", libelle="Admin", user="admin", requiert_mdp=True)]
    source = _source_postgres(base=BaseSpec(conteneur="postgres", compte="admin"))
    with pytest.raises(ValueError):
        generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], comptes)


def test_refus_compte_auto():
    assert refus_compte_auto(None) is None
    assert refus_compte_auto(PgAccount(id="l", libelle="Libre", user="backup")) is None
    # Mot de passe lu dans l'environnement du conteneur : utilisable sans
    # surveillance (le secret y vit déjà, rien de nouveau côté serveur).
    assert refus_compte_auto(
        PgAccount(id="e", libelle="Env", user="admin", requiert_mdp=True,
                  mdp_env="POSTGRES_PASSWORD")
    ) is None
    # Secret connu du seul coffre (sur le PC) : refusé, avec la piste env.
    message = refus_compte_auto(
        PgAccount(id="p", libelle="Protégé", user="admin", requiert_mdp=True)
    )
    assert message is not None and "mot de passe" in message
    assert "variable d'environnement" in message


def test_generer_script_pg_mot_de_passe_via_environnement():
    comptes = [PgAccount(id="admin", libelle="Admin", user="admin",
                         requiert_mdp=True, mdp_env="POSTGRES_PASSWORD")]
    source = _source_postgres(base=BaseSpec(conteneur="postgres", compte="admin"))
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], comptes)
    # `$POSTGRES_PASSWORD` est résolu par le shell DU CONTENEUR : seul le NOM
    # de la variable figure dans le script, jamais une valeur de secret.
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in script
    assert "-U admin" in script
    # Aucun canal stdin ni saisie : le script doit rester autonome.
    assert "docker exec -i" not in script
    assert "$(cat)" not in script


# ------------------------------------------------------- MariaDB (brique 48)
def test_generer_script_maria_seul():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_maria()], [])
    assert "mariadb-dump -uroot --all-databases" in script
    assert 'MARIA_DEST_1="$DIR_1/maria-all_${TS}.sql.gz"' in script
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup" 2' in script
    # Mot de passe résolu DANS le conteneur, jamais en clair ni sur stdin.
    assert 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"' in script
    assert "docker exec -i" not in script
    # Sans archive : ni tar, ni bascule en maintenance.
    assert "tar czf -" not in script
    assert "maintenance:mode --on" not in script


def test_generer_script_maria_et_archive_meme_source():
    """Nextcloud réel : archive fichiers ET dump MariaDB dans le même bloc,
    la base et l'archive doivent rester dans la fenêtre de maintenance."""
    source = _source_nextcloud(base_maria=BaseMariaSpec(conteneur="nextcloud-db"))
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
    pos_on = script.index("maintenance:mode --on")
    pos_tar = script.index("tar czf -")
    pos_maria = script.index("mariadb-dump")
    pos_off = script.index("maintenance_off", pos_maria)
    assert pos_on < pos_tar < pos_maria < pos_off
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup" 2' in script


def test_generer_script_maria_code_retour_capture_malgre_le_pipe():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_maria()], [])
    assert 'echo $? > "$RC_MARIA_1"' in script
    assert 'gzip -t "$MARIA_DEST_1"' in script
    assert 'rm -f -- "$MARIA_DEST_1"' in script


def test_generer_script_maria_role_explicite_sans_mdp_env():
    source = _source_maria(base_maria=BaseMariaSpec(conteneur="db", user="backup", mdp_env=""))
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
    assert "mariadb-dump -ubackup --all-databases" in script
    assert "MYSQL_PWD" not in script


# ------------------------------------------------------- MongoDB (brique 54)
def test_generer_script_mongo_seul():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_mongo()], [])
    assert "mongodump --archive --gzip" in script
    assert 'MONGO_DEST_1="$DIR_1/mongo-all_${TS}.archive.gz"' in script
    assert 'retention "$DIR_1" "monapp_????????-??????.gsbackup" 2' in script
    # Mot de passe résolu DANS le conteneur, jamais en clair ni sur stdin.
    assert '--password "$MONGO_INITDB_ROOT_PASSWORD"' in script
    assert "docker exec -i" not in script
    assert "tar czf -" not in script
    assert "maintenance:mode --on" not in script


def test_generer_script_mongo_et_archive_meme_source():
    source = _source_nextcloud(base_mongo=BaseMongoSpec(conteneur="mongodb-bdd"))
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
    pos_on = script.index("maintenance:mode --on")
    pos_tar = script.index("tar czf -")
    pos_mongo = script.index("mongodump")
    pos_off = script.index("maintenance_off", pos_mongo)
    assert pos_on < pos_tar < pos_mongo < pos_off
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup" 2' in script


def test_generer_script_mongo_code_retour_fiable_sans_pipe():
    # Contrairement à mariadb-dump/pg_dumpall, --gzip compresse déjà : pas de
    # pipe externe, donc pas de fichier `.rc` intermédiaire à capturer.
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_mongo()], [])
    assert 'RC_MONGO' not in script
    assert 'gzip -t "$MONGO_DEST_1"' in script
    assert 'rm -f -- "$MONGO_DEST_1"' in script


# ------------------------------------------------------- Redis (brique 57)
def test_generer_script_redis_seul():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_redis()], [])
    assert "redis-cli" in script
    assert 'REDIS_DEST_1="$DIR_1/redis-dump_${TS}.rdb.gz"' in script
    assert 'retention "$DIR_1" "monapp_????????-??????.gsbackup" 2' in script
    assert '-a "$REDIS_PASSWORD" --no-auth-warning' in script
    assert "docker exec -i" not in script
    assert "tar czf -" not in script


def test_generer_script_redis_code_retour_fiable_sans_pipe():
    # Comme Mongo : gzip tourne DANS le conteneur (pas de pipe externe), donc
    # pas de fichier `.rc` intermédiaire à capturer.
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_redis()], [])
    assert "RC_REDIS" not in script
    assert 'gzip -t "$REDIS_DEST_1"' in script
    assert 'rm -f -- "$REDIS_DEST_1"' in script


def test_generer_script_redis_sans_authentification():
    # Cas par défaut de l'image officielle : aucun -a si mdp_env est vide.
    source = _source_redis(base_redis=BaseRedisSpec(conteneur="redis-bdd"))
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
    assert "-a " not in script


# ------------------------------------------------------- InfluxDB (brique 57)
def test_generer_script_influx_seul():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_influx()], [])
    assert "influx backup" in script
    assert 'INFLUX_DEST_1="$DIR_1/influx-backup_${TS}.tar.gz"' in script
    assert 'retention "$DIR_1" "monapp_????????-??????.gsbackup" 2' in script
    assert '--token "$DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"' in script
    assert "docker exec -i" not in script


def test_generer_script_influx_code_retour_fiable_sans_pipe():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_influx()], [])
    assert "RC_INFLUX" not in script
    assert 'gzip -t "$INFLUX_DEST_1"' in script
    assert 'rm -f -- "$INFLUX_DEST_1"' in script


def test_generer_script_jamais_de_secret():
    # Quel que soit le contenu coché, aucun mécanisme de mot de passe ne doit
    # apparaître dans le script (ni PGPASSWORD, ni la variante stdin `-i`).
    variantes = (
        [_source_nextcloud()],
        [_source_postgres()],
        [_source_maria()],
        [_source_mongo()],
        [_source_redis()],
        [_source_influx()],
        [_source_nextcloud(), _source_postgres()],
    )
    for sources in variantes:
        script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), sources, [])
        assert "PGPASSWORD" not in script
        assert "docker exec -i" not in script


def test_generer_script_source_configuration():
    """Brique 30 : la source à chemins hôte passe par le bloc archive standard."""
    conf = SourceSauvegarde(
        id="configuration", libelle="Configuration du serveur", auto=True,
        retention_archive=10,
        archive_hote=ArchiveHoteSpec(chemins=chemins_defaut(),
                                     exclusions=list(EXCLUSIONS_DEFAUT),
                                     stacks_dir="/opt/stacks"),
    )
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud(), conf], [])
    # Bloc standard : sous-dossier, nommage <id>_<ts>, gzip -t, rétention propre.
    assert 'DIR_2="$DEST/configuration"' in script
    assert 'ARC_DEST_2="$DIR_2/configuration_${TS}.tar.gz"' in script
    assert 'gzip -t "$ARC_DEST_2"' in script
    assert 'retention "$DIR_2" "configuration_????????-??????.gsbackup" 10' in script
    # La commande spécifique vient de core/backup_config : umask + exclusions,
    # et aucun secret (le tar lit les .env côté serveur, rien ne transite).
    assert "umask 077" in script
    assert "--warning=no-file-changed" in script
    assert "--exclude=" in script
    # Le dossier des stacks est couvert par liste blanche (find), pas par
    # exclusion (brique 44, 25/08/2026) : passé jusqu'au script cron lui aussi.
    assert "find opt/stacks -maxdepth 2 -type f" in script
    assert "--null" in script
    assert "PGPASSWORD" not in script
    # Toujours aucune commande interdite.
    assert "rm -r" not in script
    assert "prune" not in script


# ------------------------------------------------- durcissements du script
def test_generer_script_durcissements():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud(), _source_postgres()], [])
    # Verrou anti-chevauchement posé AVANT le trap : un abandon pour verrou
    # occupé ne doit pas écraser derniere.json.
    assert "flock -n 9" in script
    assert script.index("flock -n 9") < script.index("trap finish EXIT")
    # Rotation du journal.
    assert 'cp -f "$LOGF" "$LOGF.old"' in script
    # Intégrité des archives + suppression du fichier partiel en échec.
    assert 'gzip -t "$ARC_DEST_1"' in script
    assert 'rm -f -- "$ARC_DEST_1"' in script
    assert 'gzip -t "$PG_DEST_2"' in script
    assert 'rm -f -- "$PG_DEST_2"' in script
    # Le code de pg_dumpall est capturé malgré le pipe vers gzip.
    assert 'echo $? > "$RC_PG_2"' in script
    # Rétention du paquet seulement après assemblage réussi.
    assert 'retention "$DIR_1" "nextcloud_????????-??????.gsbackup"' in script
    assert 'retention "$DIR_2" "postgres_????????-??????.gsbackup"' in script


# ---------------------------------------- réplication vers un second serveur (59)
def test_generer_script_sans_bloc_push_par_defaut():
    # `_FakeConfig.get` lève KeyError pour une clé absente : c'est ce que
    # `cible_distante` doit tolérer (profil sans réplication configurée).
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud()], [])
    assert "Réplication vers" not in script
    assert "rsync" not in script


def test_generer_script_bloc_push_present_si_active():
    script = generer_script(
        _FakeConfig(
            backup_remote_enabled=True,
            backup_remote_host="192.168.1.60",
            backup_remote_port=22,
            backup_remote_user="backupdrop",
            backup_remote_dir="/srv/sauvegardes-recues",
            backup_remote_key_path="/home/user/.backup-distant/id_backup",
        ),
        _Dest("/mnt/backup"), [_source_nextcloud(copie_distante=True)], [],
    )
    assert "rsync -e" in script
    # rrsync fait déjà chdir(dir) côté serveur : redonner le dossier côté
    # client doublerait le chemin (constaté le 27/08/2026 sur le vrai serveur).
    assert "backupdrop@192.168.1.60:" in script
    assert "sauvegardes-recues" not in script
    assert "--delete" not in script
    assert "--remove-source-files" not in script
    # Après le bloc de sauvegarde, avant la ligne finale.
    assert script.index("rsync -e") > script.index("== Démarrage")
    assert script.index("rsync -e") < script.index("== Fin")


def test_generer_script_echec_push_najoute_pas_au_code():
    script = generer_script(
        _FakeConfig(
            backup_remote_enabled=True, backup_remote_host="192.168.1.60",
            backup_remote_port=22, backup_remote_user="backupdrop",
            backup_remote_dir="/srv/sauvegardes-recues",
            backup_remote_key_path="/home/user/.backup-distant/id_backup",
        ),
        _Dest("/mnt/backup"), [_source_nextcloud(copie_distante=True)], [],
    )
    bloc = script[script.index("rsync -e") - 60: script.index("rsync -e") + 400]
    assert "CODE=1" not in bloc


# ------------------------------------- réplication par source (brique 60)
def test_generer_script_sans_bloc_push_si_aucune_source_cochee():
    # Réplication globale active, mais aucune source n'a `copie_distante` :
    # rien à pousser, donc aucun bloc (sinon rsync échouerait, sans source).
    script = generer_script(
        _FakeConfig(
            backup_remote_enabled=True, backup_remote_host="192.168.1.60",
            backup_remote_port=22, backup_remote_user="backupdrop",
            backup_remote_dir="/srv/sauvegardes-recues",
            backup_remote_key_path="/home/user/.backup-distant/id_backup",
        ),
        _Dest("/mnt/backup"), [_source_nextcloud()], [],
    )
    assert "rsync" not in script


def test_generer_script_push_ne_cible_que_les_sources_cochees():
    script = generer_script(
        _FakeConfig(
            backup_remote_enabled=True, backup_remote_host="192.168.1.60",
            backup_remote_port=22, backup_remote_user="backupdrop",
            backup_remote_dir="/srv/sauvegardes-recues",
            backup_remote_key_path="/home/user/.backup-distant/id_backup",
        ),
        _Dest("/mnt/backup"),
        [_source_nextcloud(copie_distante=True), _source_postgres(copie_distante=False)],
        [],
    )
    # Le push se place dans la destination et envoie `<id>/…` (brique 60).
    assert "cd /mnt/backup &&" in script
    assert "find nextcloud " in script
    ligne_push = next(l for l in script.splitlines() if "rsync -e" in l)
    assert "postgres" not in ligne_push


# --------------------------------------------- supervision Uptime Kuma (brique 65)
def test_generer_script_sans_reglage_kuma_est_inchange():
    """Non-régression : sans `kuma_push_url` configurée, le script produit est
    identique à celui d'avant la brique 65 (aucun bloc de battement de cœur).
    `_FakeConfig.get` lève KeyError pour une clé absente — c'est exactement ce
    que `core.kuma.url_push` doit tolérer (même principe que `cible_distante`
    pour la réplication, brique 59)."""
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"),
                            [_source_nextcloud()], [])
    assert "Uptime Kuma" not in script
    assert "curl" not in script


def test_generer_script_bloc_kuma_present_si_configure():
    script = generer_script(
        _FakeConfig(kuma_push_url="http://192.168.1.50:3001/api/push/abc123"),
        _Dest("/mnt/backup"), [_source_nextcloud()], [],
    )
    assert "status=up" in script
    assert "status=down" in script
    # Après le bloc de sauvegarde (et une éventuelle réplication), avant la fin.
    assert script.index("== Démarrage") < script.index("curl")
    assert script.index("curl") < script.index("== Fin")


def test_generer_script_echec_kuma_najoute_pas_au_code():
    script = generer_script(
        _FakeConfig(kuma_push_url="http://192.168.1.50:3001/api/push/abc123"),
        _Dest("/mnt/backup"), [_source_nextcloud()], [],
    )
    bloc = script[script.index("curl") - 60: script.index("curl") + 400]
    assert "CODE=1" not in bloc


def test_generer_script_kuma_apres_la_replication():
    """Les deux blocs facultatifs (brique 59 et 65) coexistent, dans l'ordre
    où `generer_script` les écrit : réplication d'abord, battement de cœur
    ensuite (il porte le résultat de TOUTE la sauvegarde, réplication comprise)."""
    script = generer_script(
        _FakeConfig(
            backup_remote_enabled=True, backup_remote_host="192.168.1.60",
            backup_remote_port=22, backup_remote_user="backupdrop",
            backup_remote_dir="/srv/sauvegardes-recues",
            backup_remote_key_path="/home/user/.backup-distant/id_backup",
            kuma_push_url="http://192.168.1.50:3001/api/push/abc123",
        ),
        _Dest("/mnt/backup"), [_source_nextcloud(copie_distante=True)], [],
    )
    assert script.index("rsync -e") < script.index("curl")


# --------------------------------------------------------------- parsing statut
def test_parser_statut_valide():
    st = parser_statut('{"date": "19/07/2026 03:00", "code": 0}')
    assert st == Statut("19/07/2026 03:00", 0)


def test_parser_statut_echec():
    st = parser_statut('{"date": "19/07/2026 03:00", "code": 1}')
    assert st.code == 1


def test_parser_statut_vide_ou_illisible():
    assert parser_statut("") == Statut("", None)
    assert parser_statut("pas du json") == Statut("", None)
    assert parser_statut("[1, 2, 3]") == Statut("", None)


def test_parser_statut_code_manquant():
    st = parser_statut('{"date": "19/07/2026 03:00"}')
    assert st.date == "19/07/2026 03:00"
    assert st.code is None


# --------------------------------- clé de déduplication de l'historique (24)
def test_horodatage_statut_cle_stable():
    """Même `derniere.json` relu dix fois = même clé, donc une seule ligne."""
    assert horodatage_statut("19/07/2026 03:00") == "2026-07-19T03:00:00"
    assert (horodatage_statut("19/07/2026 03:00")
            == horodatage_statut(" 19/07/2026 03:00 "))


def test_horodatage_statut_date_illisible():
    assert horodatage_statut("") == ""
    assert horodatage_statut("hier soir") == ""
    assert horodatage_statut(None) == ""


# ---------------------------------------------- corrections du 29/09/2026
def test_generer_script_libelle_jamais_dans_une_ligne_executable():
    # Un `"` cassait tout le script (plus aucune sauvegarde auto), un `$(…)`
    # était exécuté par cron.
    import shlex

    libelle = 'Photos "maman" $(touch /tmp/PWNED) `id`'
    script = generer_script(
        _FakeConfig(), _Dest("/srv/backups"),
        [_source_nextcloud(libelle=libelle, maintenance="")], [],
    )
    executables = [
        l for l in script.splitlines()
        if l.strip() and not l.lstrip().startswith("#")
    ]
    affectation = [l for l in executables if l.startswith("NOM_1=")]
    assert affectation == [f"NOM_1={shlex.quote(libelle)}"]
    assert shlex.split(affectation[0]) == [f"NOM_1={libelle}"]
    # Les `log` développent la variable, jamais le texte brut.
    logs = [l for l in executables if 'log "' in l and "Archive" in l]
    assert logs and all("$NOM_1" in l for l in logs)
    for ligne in executables:
        if ligne.startswith("NOM_1=") or '"libelle"' in ligne:
            continue   # affectation citée ; manifeste JSON, cité par shlex.quote
        assert "PWNED" not in ligne, ligne


def test_generer_script_libelle_multiligne_ne_sort_ni_du_commentaire_ni_des_quotes():
    import shlex

    libelle = "Nextcloud\nrm -f /etc/important"
    script = generer_script(
        _FakeConfig(), _Dest("/srv/backups"),
        [_source_nextcloud(libelle=libelle, maintenance="")], [],
    )
    lignes = script.splitlines()
    # Commentaires : le retour à la ligne est aplati.
    assert any(l.startswith("#") and "Nextcloud rm -f /etc/important" in l for l in lignes)
    # La seule ligne qui COMMENCE par la commande est la suite de l'affectation
    # citée `NOM_1='…'` : une chaîne, jamais une commande.
    i = next(k for k, l in enumerate(lignes) if l.startswith("NOM_1="))
    assert shlex.split(lignes[i] + "\n" + lignes[i + 1]) == [f"NOM_1={libelle}"]
    debuts = [k for k, l in enumerate(lignes) if l.startswith("rm -f /etc/important")]
    assert debuts == [i + 1]


def test_crontab_actuelle_lecture_normale():
    from modules.planificateur import crontab_actuelle

    assert crontab_actuelle(0, "0 3 * * * x\n", "") == "0 3 * * * x\n"
    assert crontab_actuelle(0, "", "") == ""


def test_crontab_actuelle_absente_vaut_vide():
    from modules.planificateur import crontab_actuelle

    assert crontab_actuelle(1, "", "no crontab for yannis\n") == ""


def test_crontab_actuelle_lecture_ratee_refusee():
    # Traiter ces cas comme « vide » faisait réécrire (ou vider) toute la
    # crontab de l'utilisateur.
    from modules.planificateur import crontab_actuelle

    assert crontab_actuelle(-1, "", "Timeout") is None
    assert crontab_actuelle(1, "", "crontab: Permission denied") is None
    assert crontab_actuelle(127, "", "crontab: command not found") is None


def test_lire_planification_bloc_absent():
    from modules.planificateur import lire_planification

    assert lire_planification("", MARQUEUR) == (False, None)
    assert lire_planification("0 1 * * * autre\n", MARQUEUR) == (False, None)


def test_lire_planification_relit_la_ligne_ecrite_par_l_appli():
    from modules.planificateur import lire_planification

    crontab = injecter_bloc(
        "0 1 * * * autre\n",
        "30 2 * * 1,4 '/home/y/.local/share/gestionnaire-serveur/sauvegarde.sh' >> x 2>&1",
        MARQUEUR,
    )
    assert lire_planification(crontab, MARQUEUR) == (True, (30, 2, "1,4"))
    tous = injecter_bloc("", "0 3 * * * /s.sh >> x 2>&1", MARQUEUR)
    assert lire_planification(tous, MARQUEUR) == (True, (0, 3, ""))


def test_lire_planification_ligne_retouchee_a_la_main():
    # Bloc présent mais ligne qu'on ne sait pas relire : planifié, horaire inconnu.
    from modules.planificateur import lire_planification

    crontab = injecter_bloc("", "@daily /s.sh", MARQUEUR)
    assert lire_planification(crontab, MARQUEUR) == (True, None)
    crontab = injecter_bloc("", "0 3 1 * * /s.sh", MARQUEUR)
    assert lire_planification(crontab, MARQUEUR) == (True, None)


def test_config_surchargee_ne_touche_pas_la_config():
    from modules.planificateur import ConfigSurchargee, ligne_cron

    config = _FakeConfig()
    vue = ConfigSurchargee(config, {"auto_backup_hour": 5, "auto_backup_days": "0"})
    assert ligne_cron(vue, "/s.sh", "/l.log").startswith("0 5 * * 0 ")
    assert config.get("auto_backup_hour") == 3
    assert vue.get("nextcloud_container") == "nextcloud"


def test_motifs_morceaux_par_composante():
    import fnmatch

    from modules.planificateur import motifs_morceaux

    assert motifs_morceaux(_source_nextcloud()) == ["nextcloud_*.tar.gz"]
    assert motifs_morceaux(_source_postgres()) == ["all_*.sql.gz"]
    assert motifs_morceaux(_source_maria()) == ["maria-all_*.sql.gz"]
    assert motifs_morceaux(_source_mongo()) == ["mongo-all_*.archive.gz"]
    # Jamais les sauvegardes de sécurité ni un dump fait à la main.
    for motif in motifs_morceaux(_source_nextcloud(base=BaseSpec(conteneur="pg", compte=""))):
        for nom in ("securite_20260929-101010.tar.gz", "securite_20260929-101010.sql.gz",
                    "nextcloud_20260929-101010.dump", "nextcloud_20260929-101010.gsbackup"):
            assert not fnmatch.fnmatch(nom, motif), (nom, motif)


def test_generer_script_tourne_aussi_les_morceaux_orphelins():
    script = generer_script(
        _FakeConfig(), _Dest("/srv/backups"),
        [_source_nextcloud(base=BaseSpec(conteneur="pg", compte=""))], [],
    )
    assert 'retention "$DIR_1" "nextcloud_*.tar.gz" 2' in script
    assert 'retention "$DIR_1" "all_*.sql.gz" 2' in script
    # Après la rétention des paquets, pas avant.
    assert script.index('"nextcloud_????????-??????.gsbackup"') < script.index('"nextcloud_*.tar.gz" 2')


def test_generer_script_note_le_resultat_de_l_envoi():
    """11/12/2026 : le résultat de l'envoi est noté à côté de la clé (carte
    « Copie hors-site ») et `$REPLI` alimente le battement de cœur."""
    script = generer_script(
        _FakeConfig(
            backup_remote_enabled=True, backup_remote_host="192.168.1.60",
            backup_remote_port=22, backup_remote_user="backupdrop",
            backup_remote_dir="/srv/sauvegardes-recues",
            backup_remote_key_path="/home/user/.backup-distant/id_backup",
        ),
        _Dest("/mnt/backup"), [_source_nextcloud(copie_distante=True)], [],
    )
    assert "REPLI=$?" in script
    assert "/home/user/.backup-distant/dernier-envoi" in script
    assert script.index("dernier-envoi") < script.index("== Fin")


def test_script_a_jour_detecte_un_script_perime():
    config = _FakeConfig(
        backup_remote_enabled=True, backup_remote_host="192.168.1.60",
        backup_remote_port=22, backup_remote_user="backupdrop",
        backup_remote_dir="/srv/sauvegardes-recues",
        backup_remote_key_path="/home/user/.backup-distant/id_backup",
    )
    dest, sources = _Dest("/mnt/backup"), [_source_nextcloud(copie_distante=True)]
    actuel = generer_script(config, dest, sources, [])
    assert script_a_jour(actuel, config, dest, sources, []) is True
    # Fins de ligne Windows tolérées (lecture normalisée).
    assert script_a_jour(actuel.replace("\n", "\r\n"), config, dest, sources, []) is True
    # Script installé avant l'activation de la copie distante : périmé.
    ancien = generer_script(_FakeConfig(), dest, [_source_nextcloud()], [])
    assert script_a_jour(ancien, config, dest, sources, []) is False
    # Rien d'installé : on n'affirme rien.
    assert script_a_jour("", config, dest, sources, []) is None
    assert script_a_jour(None, config, dest, sources, []) is None


def test_lecture_du_script_sans_resoudre_home():
    cmd = build_lire_script_cmd()
    assert cmd.startswith('cat "$HOME"/')
    assert "sauvegarde.sh" in cmd




# --------------------------------------------------------------------------- #
#                      Relecture avant la bêta (21/12/2026)                    #
# --------------------------------------------------------------------------- #
def test_destination_interne_sans_controle_de_montage():
    from core.backup_storage import Destination
    script = generer_script(_FakeConfig(), Destination("/srv/backups", "interne"),
                            [_source_postgres()], [])
    assert "mountpoint -q" not in script
    assert "mkdir -p /srv/backups && test -w /srv/backups" in script


def test_maintenance_refusee_saute_la_source():
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_nextcloud()], [])
    assert "maintenance:mode --on || true" not in script
    assert "maintenance:mode --off || true" not in script
    assert "refuse la maintenance" in script and 'if [ "$PRET_1" = 1 ]; then' in script
    assert "Nextcloud reste en maintenance" in script


def test_verrou_commun_avec_le_coffre():
    from core import coffre_scripts as cs
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_nextcloud()], [])
    assert cs.VERROU_APPLICATIONS_REL in script
    assert f"flock -w {cs.ATTENTE_APPLICATIONS_S} 8" in script
    # Après le trap : une attente qui échoue est notée dans derniere.json.
    assert script.index("trap finish EXIT") < script.index(cs.VERROU_APPLICATIONS_REL)


def test_verrou_commun_rendu_avant_la_copie_vers_le_second_serveur():
    """Contre-relecture du lot 1 : la copie vers B peut durer des heures, le
    coffre ne doit pas l'attendre (il renonçait au bout de 2 h)."""
    config = _FakeConfig(backup_remote_enabled=True, backup_remote_host="192.168.1.60",
                         backup_remote_port=22, backup_remote_user="backupdrop",
                         backup_remote_dir="/srv/sauvegardes-recues",
                         backup_remote_key_path="/home/user/.backup-distant/id_backup")
    script = generer_script(config, _Dest("/mnt/backup"),
                            [_source_nextcloud(copie_distante=True)], [])
    assert "rsync" in script
    assert script.index("exec 8>&-") < script.index("rsync")


@pytest.mark.skipif(__import__("shutil").which("sh") is None, reason="sh absent (Windows)")
def test_script_relecture_syntaxe_sh():
    import shutil
    import subprocess
    for source in (_source_nextcloud(), _source_postgres(), _source_maria()):
        script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [source], [])
        assert subprocess.run([shutil.which("sh"), "-n", "-c", script]).returncode == 0


def test_bandeau_derniere_sauvegarde_en_retard():
    """Relecture du 21/12/2026 (F5) : une vieille réussite n'est plus « ✔ »."""
    from datetime import datetime
    from modules.planificateur import jours_de_retard
    maintenant = datetime(2026, 12, 21, 12, 0)
    # Tous les jours : 1 jour d'écart + 1 de marge.
    assert jours_de_retard("20/12/2026 03:00", "0,1,2,3,4,5,6", maintenant) == 0
    assert jours_de_retard("11/12/2026 03:00", "0,1,2,3,4,5,6", maintenant) == 10
    # Une fois par semaine : 8 jours avant d'être en retard.
    assert jours_de_retard("14/12/2026 03:00", "1", maintenant) == 0
    assert jours_de_retard("illisible", "1", maintenant) == 0


def test_lancer_maintenant_repere_une_sauvegarde_deja_en_cours():
    """F4 : le script sort en 0 sans rien faire quand le verrou est pris."""
    from modules.planificateur import MESSAGE_DEJA_EN_COURS, sortie_deja_en_cours
    assert sortie_deja_en_cours(["[21/12/2026 03:00] " + MESSAGE_DEJA_EN_COURS])
    assert sortie_deja_en_cours(["Une\u00a0sauvegarde est DÉJÀ en cours — abandon."])
    assert not sortie_deja_en_cours(["== Fin (code 0) =="])


def test_source_marquee_par_une_restauration_inachevee_est_sautee():
    """Relecture bêta M8 : données à moitié restaurées jamais sauvegardées
    (la rotation chasserait les bonnes)."""
    import shutil
    import subprocess
    script = generer_script(_FakeConfig(), _Dest("/mnt/backup"), [_source_nextcloud()], [])
    assert "restauration_inachevee() {" in script
    assert "if restauration_inachevee nextcloud; then" in script
    sh = shutil.which("sh")
    if sh:
        res = subprocess.run([sh, "-n", "-c", script], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr
