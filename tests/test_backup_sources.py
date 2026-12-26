"""Tests de la brique 17 (sources de sauvegarde) — logique pure, sans Qt.

Couvre : round-trip JSON, tolérance fichier absent/corrompu, validation
(composante manquante, slug, compte inconnu, rétentions, maintenance, doublons),
déclaration à l'installation (`declarer_source`, brique 47 — idempotente, un
profil neuf démarre sans source fantôme), et cloisonnement par profil.
"""
import json
import os

from core import backup_sources
from core.backup_sources import (
    ArchiveSpec,
    BaseInfluxSpec,
    BaseMariaSpec,
    BaseMongoSpec,
    BaseRedisSpec,
    BaseSpec,
    SourceSauvegarde,
    backup_sources_json_path,
    charger,
    charger_pour_config,
    declarer_source,
    retirer_source,
    enregistrer,
    trouver,
    valider,
)
from core.pg_accounts import PgAccount

_COMPTES = [
    PgAccount(id="admin-metier", libelle="Admin métier", user="admin",
              requiert_mdp=True, mdp_env="POSTGRES_PASSWORD"),
    PgAccount(id="nextcloud", libelle="Nextcloud", user="nextcloud"),
]


def _source_complete(**kwargs) -> SourceSauvegarde:
    base = dict(
        id="nextcloud",
        libelle="Nextcloud",
        auto=True,
        retention_archive=2,
        retention_base=4,
        maintenance="nextcloud_occ",
        archive=ArchiveSpec(conteneur="nextcloud", chemins="config data"),
        base=BaseSpec(conteneur="postgres_nextcloud", compte="nextcloud"),
    )
    base.update(kwargs)
    return SourceSauvegarde(**base)


class _FakeConfig:
    """Config minimale : `.get` sur les clés utiles + dossier de profil."""

    def __init__(self, dossier, **values):
        self._dossier = str(dossier)
        self._values = {"stacks_dir": "/opt/stacks"}
        self._values.update(values)

    def get(self, key):
        return self._values[key]

    def chemin_donnees_profil(self):
        os.makedirs(self._dossier, exist_ok=True)
        return self._dossier


# ------------------------------------------------------------- round-trip JSON
def test_round_trip(tmp_path):
    path = str(tmp_path / "backup_sources.json")
    sources = [
        _source_complete(),
        SourceSauvegarde(id="metier", libelle="Logiciel métier", retention_base=6,
                         base=BaseSpec(conteneur="postgres-metier", compte="admin-metier")),
    ]
    enregistrer(path, sources)
    relues = charger(path)
    assert relues == sources


def test_round_trip_base_archive_personnalisee(tmp_path):
    """brique 44 (phase B) : une base non-Nextcloud survit au round-trip."""
    path = str(tmp_path / "backup_sources.json")
    sources = [_source_complete(
        archive=ArchiveSpec(conteneur="monapp", chemins="data", base="/data"),
    )]
    enregistrer(path, sources)
    relues = charger(path)
    assert relues[0].archive.base == "/data"


def test_round_trip_base_maria(tmp_path):
    """brique 48 : la composante MariaDB survit au round-trip."""
    path = str(tmp_path / "backup_sources.json")
    sources = [_source_complete(
        base=None,
        base_maria=BaseMariaSpec(conteneur="nextcloud-db", user="root",
                                 mdp_env="MYSQL_ROOT_PASSWORD"),
    )]
    enregistrer(path, sources)
    assert charger(path) == sources


def test_charger_json_sans_base_maria_retombe_sur_le_defaut(tmp_path):
    """Un JSON écrit AVANT la brique 48 (pas de clé « base_maria ») ne change
    rien au comportement existant : la composante reste simplement absente."""
    path = tmp_path / "backup_sources.json"
    path.write_text(
        '[{"id": "nextcloud", "libelle": "Nextcloud", "archive": '
        '{"conteneur": "nextcloud", "chemins": "config data"}}]',
        encoding="utf-8",
    )
    sources = charger(str(path))
    assert sources[0].base_maria is None


def test_round_trip_base_mongo(tmp_path):
    """brique 54 : la composante MongoDB survit au round-trip."""
    path = str(tmp_path / "backup_sources.json")
    sources = [_source_complete(
        base=None,
        base_mongo=BaseMongoSpec(conteneur="mongodb-bdd", user="admin",
                                 mdp_env="MONGO_INITDB_ROOT_PASSWORD", auth_db="admin"),
    )]
    enregistrer(path, sources)
    assert charger(path) == sources


def test_charger_json_sans_base_mongo_retombe_sur_le_defaut(tmp_path):
    """Un JSON écrit AVANT la brique 54 (pas de clé « base_mongo ») ne change
    rien au comportement existant : la composante reste simplement absente."""
    path = tmp_path / "backup_sources.json"
    path.write_text(
        '[{"id": "nextcloud", "libelle": "Nextcloud", "archive": '
        '{"conteneur": "nextcloud", "chemins": "config data"}}]',
        encoding="utf-8",
    )
    sources = charger(str(path))
    assert sources[0].base_mongo is None


def test_round_trip_base_redis(tmp_path):
    """brique 55 : la composante Redis survit au round-trip."""
    path = str(tmp_path / "backup_sources.json")
    sources = [_source_complete(
        base=None,
        base_redis=BaseRedisSpec(conteneur="redis-bdd", mdp_env="REDIS_PASSWORD",
                                 chemin_rdb="/data/dump.rdb"),
    )]
    enregistrer(path, sources)
    assert charger(path) == sources


def test_charger_json_sans_base_redis_retombe_sur_le_defaut(tmp_path):
    """Un JSON écrit AVANT la brique 55 (pas de clé « base_redis ») ne change
    rien au comportement existant : la composante reste simplement absente."""
    path = tmp_path / "backup_sources.json"
    path.write_text(
        '[{"id": "nextcloud", "libelle": "Nextcloud", "archive": '
        '{"conteneur": "nextcloud", "chemins": "config data"}}]',
        encoding="utf-8",
    )
    sources = charger(str(path))
    assert sources[0].base_redis is None


def test_round_trip_base_influx(tmp_path):
    """brique 55 : la composante InfluxDB survit au round-trip."""
    path = str(tmp_path / "backup_sources.json")
    sources = [_source_complete(
        base=None,
        base_influx=BaseInfluxSpec(conteneur="influxdb-bdd",
                                   token_env="DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"),
    )]
    enregistrer(path, sources)
    assert charger(path) == sources


def test_charger_json_sans_base_influx_retombe_sur_le_defaut(tmp_path):
    """Un JSON écrit AVANT la brique 55 (pas de clé « base_influx ») ne change
    rien au comportement existant : la composante reste simplement absente."""
    path = tmp_path / "backup_sources.json"
    path.write_text(
        '[{"id": "nextcloud", "libelle": "Nextcloud", "archive": '
        '{"conteneur": "nextcloud", "chemins": "config data"}}]',
        encoding="utf-8",
    )
    sources = charger(str(path))
    assert sources[0].base_influx is None


def test_charger_json_sans_base_retombe_sur_le_defaut(tmp_path):
    """Un JSON écrit AVANT la brique 44 (pas de clé « base ») ne doit rien
    changer au comportement existant — c'est tout le sens de la migration
    « sans détour » : la base implicite d'hier devient la valeur par défaut."""
    path = tmp_path / "backup_sources.json"
    path.write_text(
        '[{"id": "nextcloud", "libelle": "Nextcloud", "archive": '
        '{"conteneur": "nextcloud", "chemins": "config data"}}]',
        encoding="utf-8",
    )
    sources = charger(str(path))
    assert sources[0].archive.base == backup_sources.BASE_TAR_DEFAUT


def test_charger_fichier_absent_ou_corrompu(tmp_path):
    assert charger(str(tmp_path / "absent.json")) == []
    mauvais = tmp_path / "mauvais.json"
    mauvais.write_text("pas du json", encoding="utf-8")
    assert charger(str(mauvais)) == []
    pas_liste = tmp_path / "objet.json"
    pas_liste.write_text('{"id": "x"}', encoding="utf-8")
    assert charger(str(pas_liste)) == []


def test_trouver():
    sources = [_source_complete()]
    assert trouver(sources, "nextcloud") is sources[0]
    assert trouver(sources, "inconnu") is None
    assert trouver(sources, "") is None


# ---------------------------------------------------------------- validation
def test_valider_source_correcte():
    assert valider([_source_complete()], _COMPTES) == []


def test_valider_composante_manquante():
    erreurs = valider([_source_complete(archive=None, base=None)], _COMPTES)
    assert any("composante" in e for e in erreurs)


def test_valider_base_maria_seule_suffit():
    """brique 48 : une composante MariaDB seule satisfait « au moins une »."""
    erreurs = valider(
        [_source_complete(archive=None, base=None,
                          base_maria=BaseMariaSpec(conteneur="nextcloud-db"))],
        _COMPTES,
    )
    assert erreurs == []


def test_valider_base_maria_conteneur_obligatoire():
    erreurs = valider(
        [_source_complete(base=None, base_maria=BaseMariaSpec(conteneur=""))], _COMPTES
    )
    assert any("conteneur" in e.lower() and "mariadb" in e.lower() for e in erreurs)


def test_valider_base_maria_variable_env_invalide():
    erreurs = valider(
        [_source_complete(
            base=None,
            base_maria=BaseMariaSpec(conteneur="nextcloud-db", mdp_env="pas valide"),
        )],
        _COMPTES,
    )
    assert any("variable d'environnement" in e for e in erreurs)


def test_valider_base_mongo_seule_suffit():
    """brique 54 : une composante MongoDB seule satisfait « au moins une »."""
    erreurs = valider(
        [_source_complete(archive=None, base=None,
                          base_mongo=BaseMongoSpec(conteneur="mongodb-bdd"))],
        _COMPTES,
    )
    assert erreurs == []


def test_valider_base_mongo_conteneur_obligatoire():
    erreurs = valider(
        [_source_complete(base=None, base_mongo=BaseMongoSpec(conteneur=""))], _COMPTES
    )
    assert any("conteneur" in e.lower() and "mongodb" in e.lower() for e in erreurs)


def test_valider_base_mongo_variable_env_invalide():
    erreurs = valider(
        [_source_complete(
            base=None,
            base_mongo=BaseMongoSpec(conteneur="mongodb-bdd", mdp_env="pas valide"),
        )],
        _COMPTES,
    )
    assert any("variable d'environnement" in e for e in erreurs)


def test_valider_base_redis_seule_suffit():
    """brique 55 : une composante Redis seule satisfait « au moins une »,
    même SANS mot de passe (cas par défaut de l'image officielle)."""
    erreurs = valider(
        [_source_complete(archive=None, base=None,
                          base_redis=BaseRedisSpec(conteneur="redis-bdd"))],
        _COMPTES,
    )
    assert erreurs == []


def test_valider_base_redis_conteneur_obligatoire():
    erreurs = valider(
        [_source_complete(base=None, base_redis=BaseRedisSpec(conteneur=""))], _COMPTES
    )
    assert any("conteneur" in e.lower() and "redis" in e.lower() for e in erreurs)


def test_valider_base_redis_variable_env_invalide():
    erreurs = valider(
        [_source_complete(
            base=None,
            base_redis=BaseRedisSpec(conteneur="redis-bdd", mdp_env="pas valide"),
        )],
        _COMPTES,
    )
    assert any("variable d'environnement" in e for e in erreurs)


def test_valider_base_redis_chemin_rdb_doit_etre_absolu():
    erreurs = valider(
        [_source_complete(base=None,
                          base_redis=BaseRedisSpec(conteneur="redis-bdd", chemin_rdb="dump.rdb"))],
        _COMPTES,
    )
    assert any("rdb" in e.lower() and "absolu" in e.lower() for e in erreurs)


def test_valider_base_influx_seule_suffit():
    """brique 55 : une composante InfluxDB seule satisfait « au moins une »."""
    erreurs = valider(
        [_source_complete(archive=None, base=None,
                          base_influx=BaseInfluxSpec(conteneur="influxdb-bdd"))],
        _COMPTES,
    )
    assert erreurs == []


def test_valider_base_influx_conteneur_obligatoire():
    erreurs = valider(
        [_source_complete(base=None, base_influx=BaseInfluxSpec(conteneur=""))], _COMPTES
    )
    assert any("conteneur" in e.lower() and "influxdb" in e.lower() for e in erreurs)


def test_valider_base_influx_variable_env_invalide():
    erreurs = valider(
        [_source_complete(
            base=None,
            base_influx=BaseInfluxSpec(conteneur="influxdb-bdd", token_env="pas valide"),
        )],
        _COMPTES,
    )
    assert any("variable d'environnement" in e for e in erreurs)


def test_valider_slug_et_doublons():
    erreurs = valider([_source_complete(id="Pas Un Slug")], _COMPTES)
    assert any("slug" in e for e in erreurs)
    deux = [_source_complete(), _source_complete()]
    assert any("plusieurs sources" in e for e in valider(deux, _COMPTES))


def test_valider_libelle_et_conteneurs():
    erreurs = valider([_source_complete(libelle="")], _COMPTES)
    assert any("libellé" in e for e in erreurs)
    erreurs = valider([_source_complete(archive=ArchiveSpec(conteneur=""))], _COMPTES)
    assert any("conteneur" in e for e in erreurs)
    erreurs = valider([_source_complete(base=BaseSpec(conteneur=""))], _COMPTES)
    assert any("conteneur" in e for e in erreurs)


def test_valider_base_archive_doit_etre_absolue():
    erreurs = valider(
        [_source_complete(archive=ArchiveSpec(conteneur="nextcloud", base="relatif"))],
        _COMPTES,
    )
    assert any("base" in e.lower() and "absolu" in e.lower() for e in erreurs)
    assert valider(
        [_source_complete(archive=ArchiveSpec(conteneur="nextcloud", base="/data"))],
        _COMPTES,
    ) == []


def test_valider_retentions():
    erreurs = valider([_source_complete(retention_archive=0)], _COMPTES)
    assert any("rétention" in e for e in erreurs)
    erreurs = valider([_source_complete(retention_base=0)], _COMPTES)
    assert any("rétention" in e for e in erreurs)


def test_valider_maintenance_et_compte():
    erreurs = valider([_source_complete(maintenance="script_libre")], _COMPTES)
    assert any("maintenance" in e.lower() for e in erreurs)
    erreurs = valider(
        [_source_complete(base=BaseSpec(conteneur="pg", compte="disparu"))], _COMPTES
    )
    assert any("disparu" in e for e in erreurs)
    # Compte vide = rôle par défaut du conteneur : valide.
    assert valider([_source_complete(base=BaseSpec(conteneur="pg", compte=""))], _COMPTES) == []


# -------------------------------------------------- déclaration à l'install
def test_profil_neuf_ne_contient_aucune_source_fantome(tmp_path):
    """Le trou signalé par Yannis : un profil vierge ne doit PLUS porter de
    source « nextcloud »/« postgres » avant que rien ne soit installé — seule
    « configuration » (brique 30) est créée d'office."""
    config = _FakeConfig(tmp_path / "p1")
    sources = charger_pour_config(config, _COMPTES)
    assert [s.id for s in sources] == ["configuration"]


def test_declarer_source_ajoute_si_absente(tmp_path):
    config = _FakeConfig(tmp_path / "p1")
    spec = SourceSauvegarde(id="listmonk", libelle="listmonk",
                            archive=ArchiveSpec(conteneur="listmonk", chemins="uploads"))
    assert declarer_source(config, _COMPTES, spec) is True
    sources = charger_pour_config(config, _COMPTES)
    assert trouver(sources, "listmonk") == spec


def test_declarer_source_idempotente_ne_reecrase_pas(tmp_path):
    """Une réinstallation, ou revisiter le parcours, ne doit jamais écraser une
    source que l'utilisateur a modifiée depuis la page Sauvegardes."""
    config = _FakeConfig(tmp_path / "p1")
    spec = SourceSauvegarde(id="listmonk", libelle="listmonk",
                            archive=ArchiveSpec(conteneur="listmonk", chemins="uploads"))
    declarer_source(config, _COMPTES, spec)
    sources = charger_pour_config(config, _COMPTES)
    trouver(sources, "listmonk").retention_archive = 42
    enregistrer(backup_sources_json_path(config), sources)

    # Rejouer la déclaration (ex. réinstallation) : rien n'écrase la modif.
    assert declarer_source(config, _COMPTES, spec) is False
    relues = charger_pour_config(config, _COMPTES)
    assert trouver(relues, "listmonk").retention_archive == 42


# ------------------------------------------------- retrait (brique 65)
def test_retirer_source_retire_et_laisse_le_reste(tmp_path):
    config = _FakeConfig(tmp_path / "p1")
    spec = SourceSauvegarde(id="listmonk", libelle="listmonk",
                            archive=ArchiveSpec(conteneur="listmonk", chemins="uploads"))
    declarer_source(config, _COMPTES, spec)

    assert retirer_source(config, _COMPTES, "listmonk") is True
    sources = charger_pour_config(config, _COMPTES)
    assert trouver(sources, "listmonk") is None
    # La source « configuration », elle, n'a pas bougé.
    assert trouver(sources, "configuration") is not None


def test_retirer_source_id_absent_ne_change_rien(tmp_path):
    """Idempotente comme sa jumelle `declarer_source` : deux clics de suite sur
    « Retirer la déclaration » ne doivent pas lever ni vider le registre."""
    config = _FakeConfig(tmp_path / "p1")
    avant = [s.id for s in charger_pour_config(config, _COMPTES)]
    assert retirer_source(config, _COMPTES, "jamais-declaree") is False
    assert [s.id for s in charger_pour_config(config, _COMPTES)] == avant


def test_retirer_source_persiste_sur_disque(tmp_path):
    """Le retrait est écrit, pas seulement appliqué en mémoire."""
    config = _FakeConfig(tmp_path / "p1")
    spec = SourceSauvegarde(id="jellyfin", libelle="Jellyfin",
                            archive=ArchiveSpec(conteneur="jellyfin"))
    declarer_source(config, _COMPTES, spec)
    retirer_source(config, _COMPTES, "jellyfin")
    relues = charger(backup_sources_json_path(config))
    assert [s.id for s in relues] == ["configuration"]


def test_charger_pour_config_ajoute_la_source_configuration(tmp_path):
    """Brique 30 : la source « configuration » est créée d'office, une seule fois."""
    config = _FakeConfig(tmp_path / "p1", stacks_dir="/srv/stacks")
    sources = charger_pour_config(config, _COMPTES)
    conf = trouver(sources, "configuration")
    assert conf is not None and conf.auto is True
    assert conf.retention_archive == 10
    assert conf.archive_hote is not None
    assert conf.archive_hote.stacks_dir == "/srv/stacks"
    assert "/srv/stacks" not in conf.archive_hote.chemins  # plus mélangé aux chemins fixes
    assert "/etc/fstab" in conf.archive_hote.chemins
    assert conf.archive_hote.exclusions   # exclusions par défaut non vides
    # Deux accès successifs n'en créent pas deux, et une modification survit.
    conf.retention_archive = 20
    enregistrer(backup_sources_json_path(config), sources)
    relues = charger_pour_config(config, _COMPTES)
    assert len([s for s in relues if s.id == "configuration"]) == 1
    assert trouver(relues, "configuration").retention_archive == 20


def test_registre_anterieur_gagne_la_source_configuration(tmp_path):
    """Un registre créé AVANT la brique 30 (sans « configuration ») la gagne."""
    config = _FakeConfig(tmp_path / "p1")
    enregistrer(backup_sources_json_path(config), [_source_complete()])
    sources = charger_pour_config(config, _COMPTES)
    assert [s.id for s in sources] == ["nextcloud", "configuration"]


def test_charger_pour_config_ecrit_puis_relit_sans_recreation(tmp_path):
    config = _FakeConfig(tmp_path / "p1")
    premieres = charger_pour_config(config, _COMPTES)
    assert os.path.exists(backup_sources_json_path(config))
    # Deuxième accès : le fichier fait foi (pas de reconstruction).
    premieres[0].libelle = "Ma configuration"
    enregistrer(backup_sources_json_path(config), premieres)
    relues = charger_pour_config(config, _COMPTES)
    assert relues[0].libelle == "Ma configuration"
    assert relues == premieres


# -------------------------------- migration copie_distante (brique 60)
def test_migration_copie_distante_active_si_replication_globale_active(tmp_path):
    """Un fichier écrit avant la brique 60 (pas de champ `copie_distante`) :
    si la réplication globale (brique 59) tournait déjà, les sources
    existantes ne doivent pas voir leur copie coupée silencieusement."""
    config = _FakeConfig(tmp_path / "p1", backup_remote_enabled=True)
    path = backup_sources_json_path(config)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"id": "nextcloud", "libelle": "Nextcloud",
                   "archive": {"conteneur": "nextcloud", "chemins": "config data"}}], f)
    sources = charger_pour_config(config, _COMPTES)
    assert trouver(sources, "nextcloud").copie_distante is True
    # La migration est écrite (via `enregistrer`) : elle ne dépend plus du
    # réglage global au rechargement suivant, même si celui-ci passe à Faux.
    config_desactive = _FakeConfig(tmp_path / "p1", backup_remote_enabled=False)
    relues = charger_pour_config(config_desactive, _COMPTES)
    assert trouver(relues, "nextcloud").copie_distante is True


def test_migration_copie_distante_inactive_si_replication_globale_inactive(tmp_path):
    config = _FakeConfig(tmp_path / "p1", backup_remote_enabled=False)
    path = backup_sources_json_path(config)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"id": "nextcloud", "libelle": "Nextcloud",
                   "archive": {"conteneur": "nextcloud", "chemins": "config data"}}], f)
    sources = charger_pour_config(config, _COMPTES)
    assert trouver(sources, "nextcloud").copie_distante is False


def test_nouvelle_source_apres_migration_repart_a_false(tmp_path):
    """Une source déclarée APRÈS cette brique n'hérite jamais du réglage
    global : `copie_distante` est désormais un choix explicite, plus un
    défaut hérité (contrairement aux sources déjà là avant la migration)."""
    config = _FakeConfig(tmp_path / "p1", backup_remote_enabled=True)
    path = backup_sources_json_path(config)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"id": "nextcloud", "libelle": "Nextcloud",
                   "archive": {"conteneur": "nextcloud", "chemins": "config data"}}], f)
    charger_pour_config(config, _COMPTES)  # migration jouée + persistée
    spec = SourceSauvegarde(id="listmonk", libelle="listmonk",
                            archive=ArchiveSpec(conteneur="listmonk", chemins="uploads"))
    declarer_source(config, _COMPTES, spec)
    sources = charger_pour_config(config, _COMPTES)
    assert trouver(sources, "nextcloud").copie_distante is True
    assert trouver(sources, "listmonk").copie_distante is False


def test_case_cochee_apres_coup_relue_par_la_copie_hors_site(tmp_path):
    """22/10/2026 : la carte « Copie hors-site » affirmait qu'aucune source
    n'était cochée alors qu'une l'était. Elle relit désormais le registre à
    chaque affichage : vérifie qu'une case cochée APRÈS un premier chargement
    est bien vue au chargement suivant, jusqu'au dossier à pousser."""
    from core.backup_distant import dossiers_a_repliquer

    config = _FakeConfig(tmp_path / "p1", backup_remote_enabled=True)
    path = backup_sources_json_path(config)
    sources = charger_pour_config(config, _COMPTES)
    assert dossiers_a_repliquer("/srv/sauvegardes", sources) == []
    # Ce que fait l'onglet Sources quand on coche la case puis enregistre.
    sources[0].copie_distante = True
    enregistrer(path, sources)
    relues = charger_pour_config(config, _COMPTES)
    assert dossiers_a_repliquer("/srv/sauvegardes/", relues) == [
        f"/srv/sauvegardes/{relues[0].id}"
    ]


def test_copie_distante_lue_avec_normalisation(tmp_path):
    """Un registre retouché à la main : `bool("false")` vaudrait Vrai, la
    lecture normalise donc le texte (casse, espaces, espace insécable)."""
    path = tmp_path / "backup_sources.json"
    valeurs = {
        "a": True, "b": "TRUE", "c": "\u00a0Oui ", "d": 1,
        "e": "false", "f": " Non", "g": 0, "h": None, "i": "peut-être",
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump([
            {"id": cle, "libelle": cle, "copie_distante": valeur,
             "archive": {"conteneur": "x", "chemins": "data"}}
            for cle, valeur in valeurs.items()
        ], f)
    lues = {s.id: s.copie_distante for s in charger(str(path))}
    assert lues == {
        "a": True, "b": True, "c": True, "d": True,
        "e": False, "f": False, "g": False, "h": False, "i": False,
    }


def test_cloisonnement_par_profil(tmp_path):
    """Deux profils → deux registres indépendants, chacun avec SA déclaration."""
    profil_a = _FakeConfig(tmp_path / "profils" / "a")
    profil_b = _FakeConfig(tmp_path / "profils" / "b")
    spec_a = SourceSauvegarde(id="postgres-metier", libelle="Postgres",
                              base=BaseSpec(conteneur="postgres-metier"))
    spec_b = SourceSauvegarde(id="postgres-metier", libelle="Postgres",
                              base=BaseSpec(conteneur="postgres-bureau"))
    declarer_source(profil_a, _COMPTES, spec_a)
    declarer_source(profil_b, _COMPTES, spec_b)
    assert backup_sources_json_path(profil_a) != backup_sources_json_path(profil_b)
    sources_a = charger_pour_config(profil_a, _COMPTES)
    sources_b = charger_pour_config(profil_b, _COMPTES)
    assert trouver(sources_a, "postgres-metier").base.conteneur == "postgres-metier"
    assert trouver(sources_b, "postgres-metier").base.conteneur == "postgres-bureau"
    # Modifier un profil ne touche pas l'autre.
    trouver(sources_a, "postgres-metier").libelle = "Métier maison"
    enregistrer(backup_sources_json_path(profil_a), sources_a)
    assert trouver(charger_pour_config(profil_b, _COMPTES), "postgres-metier").libelle == "Postgres"


def test_aucun_secret_dans_le_fichier(tmp_path):
    """Le registre ne contient jamais de valeur de mot de passe."""
    from unittest.mock import patch
    path = str(tmp_path / "backup_sources.json")
    with patch("core.fichiers_proteges.protection_disponible", return_value=False):
        enregistrer(path, [_source_complete()])
    contenu = open(path, encoding="utf-8").read()
    # Seule la RÉFÉRENCE au compte figure ici : jamais de champ de mot de passe.
    assert "PGPASSWORD" not in contenu
    assert "mdp" not in contenu and "password" not in contenu.lower()
