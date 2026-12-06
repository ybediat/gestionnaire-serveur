"""Archive « à froid » (`ArchiveSpec.mode == "arret"`, 23/09/2026).

Née d'OpenCloud, étendue le même jour à toutes les applications qui écrivent
une base SQLite dans leurs chemins archivés, avec la base de Paperless
ajoutée à sa recette.

Le constat : l'ancienne recette OpenCloud (`docker exec opencloud tar czf -`)
passait `gzip -t` mais perdait les attributs étendus (tar BusyBox), où le
pilote `posix` d'OpenCloud range ses métadonnées — archive « réussie »,
restauration inutilisable. Couvre : la recette du catalogue, le modèle
(round-trip, validation, migration d'un registre existant), les commandes
de sauvegarde / restauration / script cron, la fixture `--fake`, et — quand
un `sh` est disponible — l'EXÉCUTION du script d'arrêt/redémarrage contre un
faux `docker`, parce que la sémantique de `trap` est la partie la plus facile
à se tromper sans rien voir.
"""
import os
import shutil
import subprocess

import pytest

from core import backup_sources
from core.backup_sources import (
    ArchiveSpec,
    SourceSauvegarde,
    backup_sources_json_path,
    charger_pour_config,
    depuis_dict,
    en_dict,
    enregistrer,
    trouver,
    valider,
)
from modules.backups import (
    IMAGE_TAR_XATTRS,
    build_archive_a_froid_cmd,
    build_archive_source_cmd,
    build_nextcloud_tar_cmd,
    build_tar_volumes_flux_cmd,
)
from modules.planificateur import generer_script
from modules.restauration import (
    build_restore_archive_a_froid_cmd,
    build_restore_archive_cmd,
    build_restore_archive_source_cmd,
)
from parcours.catalogue import SPEC_BACKUP_OPENCLOUD

_ARCHIVE_OC = ArchiveSpec(conteneur="opencloud", chemins="etc/opencloud var/lib/opencloud",
                          base="/", mode="arret")


class _FakeConfig:
    def __init__(self, dossier, **values):
        self._dossier = str(dossier)
        self._values = {"stacks_dir": "/opt/stacks", "nextcloud_container": "nextcloud"}
        self._values.update(values)

    def get(self, key):
        return self._values[key]

    def chemin_donnees_profil(self):
        os.makedirs(self._dossier, exist_ok=True)
        return self._dossier


class _Dest:
    def __init__(self, directory):
        self.dir = directory
        self.check_cmd = None
        self.avert = None


# ------------------------------------------------------------------ recette
def test_recette_opencloud_est_a_froid():
    assert SPEC_BACKUP_OPENCLOUD.archive.mode == "arret"
    assert SPEC_BACKUP_OPENCLOUD.archive.chemins == "etc/opencloud var/lib/opencloud"
    assert SPEC_BACKUP_OPENCLOUD.archive.base == "/"


# Décision du 23/09/2026 : tout ce qui écrit une base (SQLite, monde Minecraft)
# ou des xattrs dans ses chemins archivés passe à froid. Le reste reste à chaud.
_A_FROID = {
    "opencloud", "dockge", "uptime-kuma", "sftpgo", "sftp", "npm", "prowlarr", "qbittorrent",
    "sonarr", "radarr", "bazarr", "seerr", "authelia", "pgadmin", "vaultwarden", "jellyfin", "navidrome",
    "trilium", "paperless", "pangolin", "mumble", "gotosocial", "minecraft",
}
_A_CHAUD = {"nextcloud", "listmonk", "homepage", "adguardhome", "radicale", "wordpress",
            "stirling-pdf"}


def test_repartition_a_froid_des_recettes_du_catalogue():
    from couverture_sauvegarde import specs_connues

    avec_archive = {s.id: s.archive.mode for s in specs_connues() if s.archive is not None}
    assert set(avec_archive) == _A_FROID | _A_CHAUD
    assert {i for i, m in avec_archive.items() if m == "arret"} == _A_FROID


def test_table_de_migration_suit_les_recettes():
    """`core` n'importe pas `parcours` : la table de migration est une copie.
    Une recette passée à froid sans entrée ici laisserait les sources déjà
    déclarées sur l'ancienne méthode, sans que rien ne le signale."""
    from couverture_sauvegarde import specs_connues

    attendu = {(s.id, s.archive.chemins, s.archive.base)
               for s in specs_connues() if s.archive is not None and s.archive.mode == "arret"}
    assert backup_sources._RECETTES_A_FROID == attendu


def test_paperless_dumpe_sa_base_comme_listmonk():
    from parcours.catalogue import SPEC_BACKUP_LISTMONK, SPEC_BACKUP_PAPERLESS

    assert SPEC_BACKUP_PAPERLESS.base.conteneur == "paperless-db"
    # Compte vide = `-U "${POSTGRES_USER:-postgres}"`, lu dans le conteneur :
    # le mécanisme qui couvre déjà listmonk (POSTGRES_USER=listmonk).
    assert SPEC_BACKUP_PAPERLESS.base.compte == SPEC_BACKUP_LISTMONK.base.compte == ""


# ------------------------------------------------------------------- modèle
def test_mode_par_defaut_exec_et_absent_du_json():
    """Une source sans archive à froid garde EXACTEMENT son JSON d'avant."""
    s = SourceSauvegarde(id="x", libelle="X", archive=ArchiveSpec(conteneur="x"))
    assert s.archive.mode == "exec"
    assert "mode" not in en_dict(s)["archive"]


def test_round_trip_mode_arret():
    s = SourceSauvegarde(id="opencloud", libelle="OpenCloud", archive=_ARCHIVE_OC)
    item = en_dict(s)
    assert item["archive"]["mode"] == "arret"
    assert depuis_dict(item).archive.mode == "arret"


def test_json_ancien_sans_mode_lu_en_exec():
    item = {"id": "x", "libelle": "X", "archive": {"conteneur": "x", "chemins": "data"}}
    assert depuis_dict(item).archive.mode == "exec"


def test_valider_refuse_un_mode_inconnu():
    s = SourceSauvegarde(id="x", libelle="X",
                         archive=ArchiveSpec(conteneur="x", base="/", mode="magique"))
    assert any("mode d'archive inconnu" in e for e in valider([s], []))
    s.archive.mode = "arret"
    assert valider([s], []) == []


# ----------------------------------------------------------------- migration
def _ancienne_source_opencloud(**archive) -> SourceSauvegarde:
    valeurs = dict(conteneur="opencloud", chemins="etc/opencloud var/lib/opencloud", base="/")
    valeurs.update(archive)
    return SourceSauvegarde(id="opencloud", libelle="OpenCloud", auto=True,
                            archive=ArchiveSpec(**valeurs))


def test_migration_passe_l_ancienne_recette_opencloud_a_froid(tmp_path):
    """`declarer_source` ne réécrit jamais une source existante : sans cette
    migration, un OpenCloud déjà déclaré garderait la recette inutilisable."""
    config = _FakeConfig(tmp_path / "p")
    enregistrer(backup_sources_json_path(config), [_ancienne_source_opencloud()])
    sources = charger_pour_config(config, [])
    assert trouver(sources, "opencloud").archive.mode == "arret"
    # Écrite sur disque, pas seulement en mémoire.
    relues = backup_sources.charger(backup_sources_json_path(config))
    assert trouver(relues, "opencloud").archive.mode == "arret"


def test_migration_suit_un_conteneur_renomme(tmp_path):
    """La Couverture résout le vrai nom (`opencloud-opencloud-1`) : même recette."""
    config = _FakeConfig(tmp_path / "p")
    enregistrer(backup_sources_json_path(config),
                [_ancienne_source_opencloud(conteneur="opencloud-opencloud-1")])
    assert trouver(charger_pour_config(config, []), "opencloud").archive.mode == "arret"


def test_migration_ne_touche_pas_des_chemins_retouches(tmp_path):
    """Un choix humain (chemins modifiés) n'est pas réécrit."""
    config = _FakeConfig(tmp_path / "p")
    enregistrer(backup_sources_json_path(config),
                [_ancienne_source_opencloud(chemins="var/lib/opencloud")])
    assert trouver(charger_pour_config(config, []), "opencloud").archive.mode == "exec"


def test_migration_couvre_les_applications_sqlite(tmp_path):
    config = _FakeConfig(tmp_path / "p")
    vw = SourceSauvegarde(id="vaultwarden", libelle="Vaultwarden",
                          archive=ArchiveSpec(conteneur="vaultwarden-vaultwarden-1",
                                              chemins=".", base="/data"))
    enregistrer(backup_sources_json_path(config), [vw])
    assert trouver(charger_pour_config(config, []), "vaultwarden").archive.mode == "arret"


def test_migration_laisse_a_chaud_ce_qui_n_a_pas_de_base(tmp_path):
    config = _FakeConfig(tmp_path / "p")
    hp = SourceSauvegarde(id="homepage", libelle="Homepage",
                          archive=ArchiveSpec(conteneur="homepage", chemins=".",
                                              base="/app/config"))
    enregistrer(backup_sources_json_path(config), [hp])
    assert trouver(charger_pour_config(config, []), "homepage").archive.mode == "exec"


def _paperless_sans_base(conteneur: str) -> SourceSauvegarde:
    return SourceSauvegarde(
        id="paperless", libelle="Paperless-ngx",
        archive=ArchiveSpec(conteneur=conteneur, chemins="data media consume",
                            base="/usr/src/paperless"),
    )


@pytest.mark.parametrize("appli, base_attendue", [
    ("paperless", "paperless-db"),                      # container_name respecté
    ("paperless-webserver-1", "paperless-db-1"),        # nommage Compose par défaut
    ("mes-docs-webserver-2", "mes-docs-db-2"),          # projet renommé
])
def test_migration_ajoute_la_base_paperless(tmp_path, appli, base_attendue):
    config = _FakeConfig(tmp_path / "p")
    enregistrer(backup_sources_json_path(config), [_paperless_sans_base(appli)])
    source = trouver(charger_pour_config(config, []), "paperless")
    assert source.base.conteneur == base_attendue
    assert source.base.compte == ""
    assert source.archive.mode == "arret"


def test_migration_paperless_nom_indevinable_ne_touche_pas_la_base(tmp_path):
    config = _FakeConfig(tmp_path / "p")
    enregistrer(backup_sources_json_path(config), [_paperless_sans_base("mon-paperless")])
    assert trouver(charger_pour_config(config, []), "paperless").base is None


def test_migration_paperless_ne_remplace_pas_une_base_choisie(tmp_path):
    config = _FakeConfig(tmp_path / "p")
    source = _paperless_sans_base("paperless")
    source.base = backup_sources.BaseSpec(conteneur="ma-base", compte="")
    enregistrer(backup_sources_json_path(config), [source])
    assert trouver(charger_pour_config(config, []), "paperless").base.conteneur == "ma-base"


# ------------------------------------------------------------------ commandes
def test_flux_tar_gnu_avec_xattrs_sur_les_volumes():
    cmd = build_tar_volumes_flux_cmd("opencloud", ["etc/opencloud", "var/lib/opencloud"], "/")
    assert cmd.startswith("docker run --rm --network none --volumes-from opencloud ")
    assert IMAGE_TAR_XATTRS in cmd
    assert "--xattrs --xattrs-include='user.*' --numeric-owner" in cmd
    assert cmd.endswith("-czf - -C / etc/opencloud var/lib/opencloud")
    assert "docker exec" not in cmd


def test_archive_a_froid_arrete_puis_relance():
    cmd = build_archive_a_froid_cmd("opencloud", ["etc/opencloud"], "/srv/b/oc.tar.gz", "/")
    assert cmd.startswith("sh -c ")
    assert cmd.endswith("> /srv/b/oc.tar.gz")
    assert 'docker stop -t 60 "$C" >/dev/null' in cmd
    assert "trap 'docker start \"$C\" >/dev/null' EXIT" in cmd.replace("'\"'\"'", "'")
    # Seul le tar écrit sur la sortie standard (qui EST l'archive).
    assert "--volumes-from opencloud" in cmd


def test_dispatch_selon_le_mode():
    exec_ = ArchiveSpec(conteneur="nc", chemins="config data")
    assert build_archive_source_cmd(exec_, "/d/x.tar.gz") == build_nextcloud_tar_cmd(
        "nc", ["config", "data"], "/d/x.tar.gz")
    assert build_archive_source_cmd(_ARCHIVE_OC, "/d/x.tar.gz").startswith("sh -c ")


def test_restauration_a_froid_tar_gnu_sans_pipe():
    cmd = build_restore_archive_a_froid_cmd("/srv/b/oc.tar.gz", "opencloud", "/")
    assert cmd.startswith("docker run --rm -i --network none --volumes-from opencloud ")
    assert "--xattrs --xattrs-include='user.*' --numeric-owner -xzf - -C /" in cmd
    assert cmd.endswith("< /srv/b/oc.tar.gz")
    assert "|" not in cmd


def test_restauration_dispatch_selon_le_mode():
    assert build_restore_archive_source_cmd("/f.tar.gz", _ARCHIVE_OC) == \
        build_restore_archive_a_froid_cmd("/f.tar.gz", "opencloud", "/")
    exec_ = ArchiveSpec(conteneur="nc", base="/var/www/html")
    assert build_restore_archive_source_cmd("/f.tar.gz", exec_) == \
        build_restore_archive_cmd("/f.tar.gz", "nc", "/var/www/html")


def test_script_cron_opencloud_a_froid(tmp_path):
    config = _FakeConfig(tmp_path / "p", auto_backup_days="1", auto_backup_hour=3,
                         auto_backup_minute=0)
    source = SourceSauvegarde(id="opencloud", libelle="OpenCloud", auto=True,
                              archive=_ARCHIVE_OC)
    script = generer_script(config, _Dest("/srv/backups"), [source], [])
    assert "--volumes-from opencloud" in script
    assert "docker exec opencloud tar" not in script
    # La destination reste une référence shell, développée à l'exécution.
    assert '> "$ARC_DEST_1"' in script


def test_fixture_fake_repond_aux_deux_commandes():
    from core.ssh import FakeSshService

    fake = FakeSshService()
    for cmd in (
        build_archive_a_froid_cmd("opencloud", ["etc/opencloud"], "/srv/b/oc.tar.gz", "/"),
        build_restore_archive_a_froid_cmd("/srv/b/oc.tar.gz", "opencloud", "/"),
    ):
        assert fake.run(cmd).exit_code == 0, cmd


# --------------------------------------------- exécution réelle du script sh
_SH = shutil.which("sh")


def _faux_docker(dossier, rc_tar: int, etat: str = "true") -> str:
    """Un `docker` qui journalise ses appels et imite inspect/stop/start/run."""
    journal = os.path.join(dossier, "journal.txt")
    script = os.path.join(dossier, "docker")
    with open(script, "w", newline="\n") as fh:
        fh.write(
            "#!/bin/sh\n"
            f'echo "$1" >> "{journal.replace(os.sep, "/")}"\n'
            'case "$1" in\n'
            f"  inspect) echo {etat} ;;\n"
            "  stop|start) echo opencloud ;;\n"   # vrai docker : écrit le nom sur stdout
            f"  run) echo ARCHIVE; exit {rc_tar} ;;\n"
            "esac\n"
        )
    os.chmod(script, 0o755)
    return journal


def _executer(tmp_path, rc_tar: int, etat: str = "true"):
    journal = _faux_docker(str(tmp_path), rc_tar, etat)
    dest = (tmp_path / "oc.tar.gz").as_posix()
    cmd = build_archive_a_froid_cmd("opencloud", ["etc/opencloud"], dest, "/")
    env = dict(os.environ)
    env["PATH"] = str(tmp_path) + os.pathsep + env.get("PATH", "")
    res = subprocess.run([_SH, "-c", cmd], env=env, capture_output=True, text=True,
                         timeout=30)
    with open(journal) as fh:
        appels = fh.read().split()
    with open(tmp_path / "oc.tar.gz") as fh:
        contenu = fh.read()
    return res.returncode, appels, contenu


@pytest.mark.skipif(_SH is None, reason="pas de sh sur ce poste")
def test_sh_succes_arrete_archive_relance(tmp_path):
    code, appels, contenu = _executer(tmp_path, rc_tar=0)
    assert code == 0
    assert appels == ["inspect", "stop", "run", "start"]
    # stop/start n'ont RIEN écrit dans l'archive.
    assert contenu.strip() == "ARCHIVE"


@pytest.mark.skipif(_SH is None, reason="pas de sh sur ce poste")
def test_sh_echec_du_tar_relance_quand_meme_et_rend_le_code(tmp_path):
    code, appels, _ = _executer(tmp_path, rc_tar=2)
    assert code == 2
    assert appels[-1] == "start"


@pytest.mark.skipif(_SH is None, reason="pas de sh sur ce poste")
def test_sh_conteneur_deja_arrete_reste_arrete(tmp_path):
    code, appels, _ = _executer(tmp_path, rc_tar=0, etat="false")
    assert code == 0
    assert appels == ["inspect", "run"]
