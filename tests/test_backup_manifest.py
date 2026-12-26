"""Format portable des nouveaux jeux de sauvegarde."""
import hashlib
import os

import pytest

from core import backup_manifest, backup_sources, pg_accounts


def _source():
    return backup_sources.SourceSauvegarde(
        id="nextcloud", libelle="Nextcloud",
        archive=backup_sources.ArchiveSpec("nextcloud", "config data", "/var/www/html"),
        base=backup_sources.BaseSpec("postgres", "sauvegarde"),
    )


def test_manifeste_round_trip_transporte_la_source_sans_secret():
    compte = pg_accounts.PgAccount(
        "sauvegarde", "Sauvegarde", "backup", True, "postgres", "POSTGRES_PASSWORD"
    )
    manifeste = backup_manifest.construire(
        _source(), horodatage="20260911-153000", serveur="srv-maison",
        artefacts=[{"role": "fichiers", "format": "tar.gz",
                    "fichier": "nextcloud_20260911-153000.tar.gz"}],
        empreintes="nextcloud_20260911-153000.sha256", compte=compte,
    )
    relu = backup_manifest.lire(backup_manifest.en_json(manifeste))
    assert relu is not None
    assert relu["source"]["id"] == "nextcloud"
    assert backup_manifest.compte_postgres(relu).user == "backup"
    texte = backup_manifest.en_json(manifeste)
    assert "valeur-secrete" not in texte
    assert "POSTGRES_PASSWORD" in texte  # le nom de variable n'est pas son contenu


def test_manifeste_refuse_format_et_chemin_hostile():
    manifeste = backup_manifest.construire(
        _source(), horodatage="20260911-153000", serveur="srv",
        artefacts=[{"role": "base", "format": "dump", "fichier": "../vol.dump"}],
        empreintes="nextcloud.sha256",
    )
    assert backup_manifest.lire(backup_manifest.en_json(manifeste)) is None
    manifeste["artefacts"][0]["fichier"] = "base.dump"
    manifeste["format"] = "autre"
    assert backup_manifest.lire(backup_manifest.en_json(manifeste)) is None


def test_commandes_ecrivent_atomiquement_dans_le_jeu():
    dossier = "/srv/backups/nextcloud"
    sha = dossier + "/nextcloud_20260911-153000.sha256"
    cmd = backup_manifest.build_ecrire_empreintes_cmd(
        dossier, [dossier + "/a.tar.gz", dossier + "/all.sql.gz"], sha,
    )
    assert "sha256sum -- a.tar.gz all.sql.gz" in cmd
    assert ".part" in cmd and "mv --" in cmd
    manifeste = backup_manifest.build_ecrire_manifeste_cmd(
        dossier + "/nextcloud_20260911-153000.backup.json"
    )
    assert "cat >" in manifeste and ".part" in manifeste and "mv --" in manifeste
    verification = backup_manifest.build_verifier_empreintes_cmd(
        dossier, "nextcloud_20260911-153000.sha256"
    )
    assert verification == (
        "cd /srv/backups/nextcloud && "
        "sha256sum -c -- nextcloud_20260911-153000.sha256 > /dev/null"
    )


def test_paquet_unique_est_publie_avant_suppression_des_pieces():
    cmd = backup_manifest.build_creer_paquet_cmd(
        "/srv/backups/nextcloud",
        ["/srv/backups/nextcloud/fichiers.tar.gz",
         "/srv/backups/nextcloud/jeu.sha256",
         "/srv/backups/nextcloud/jeu.backup.json"],
        "/srv/backups/nextcloud/nextcloud_20260911-153000.gsbackup",
    )
    assert "tar -cf .nextcloud_20260911-153000.gsbackup.part" in cmd
    assert "tar -tf .nextcloud_20260911-153000.gsbackup.part" in cmd
    assert cmd.index("mv --") < cmd.index("rm -f --")
    assert "rm -f -- fichiers.tar.gz jeu.sha256 jeu.backup.json || true" in cmd


def test_listing_paquet_refuse_les_chemins_et_verifie_le_manifeste():
    membres, nom = backup_manifest.valider_listing_paquet(
        "fichiers.tar.gz\njeu.sha256\njeu.backup.json\n"
    )
    assert nom == "jeu.backup.json"
    manifeste = backup_manifest.construire(
        _source(), horodatage="20260911-153000", serveur="srv",
        artefacts=[{"role": "fichiers", "format": "tar.gz",
                    "fichier": "fichiers.tar.gz"}],
        empreintes="jeu.sha256",
    )
    assert backup_manifest.valider_membres_manifeste(manifeste, membres, nom) == [
        "fichiers.tar.gz", "jeu.sha256", "jeu.backup.json"
    ]
    with pytest.raises(ValueError, match="contenu du paquet invalide"):
        backup_manifest.valider_listing_paquet("../fichier\njeu.backup.json\n")
    with pytest.raises(ValueError, match="ne correspond pas"):
        backup_manifest.valider_membres_manifeste(
            manifeste, membres + ["surprise"], nom
        )


def test_verifier_jeu_local_valide_tous_les_artefacts(tmp_path):
    artefact = tmp_path / "nextcloud_20260911-153000.tar.gz"
    artefact.write_bytes(b"sauvegarde-test")
    digest = hashlib.sha256(artefact.read_bytes()).hexdigest()
    sha = tmp_path / "nextcloud_20260911-153000.sha256"
    sha.write_text(f"{digest}  {artefact.name}\n", encoding="utf-8")
    manifeste = backup_manifest.construire(
        _source(), horodatage="20260911-153000", serveur="srv",
        artefacts=[{"role": "fichiers", "format": "tar.gz", "fichier": artefact.name}],
        empreintes=sha.name,
    )
    chemin_manifeste = tmp_path / "nextcloud_20260911-153000.backup.json"
    chemin_manifeste.write_text(backup_manifest.en_json(manifeste), encoding="utf-8")

    relu, fichiers = backup_manifest.verifier_jeu_local(str(chemin_manifeste))

    assert relu["source"]["id"] == "nextcloud"
    assert [os.path.basename(path) for path in fichiers] == [
        artefact.name, sha.name, chemin_manifeste.name,
    ]


def test_verifier_jeu_local_refuse_un_artefact_modifie(tmp_path):
    artefact = tmp_path / "base.dump"
    artefact.write_bytes(b"avant")
    sha = tmp_path / "jeu.sha256"
    sha.write_text(
        f"{hashlib.sha256(artefact.read_bytes()).hexdigest()}  {artefact.name}\n",
        encoding="utf-8",
    )
    manifeste = backup_manifest.construire(
        _source(), horodatage="20260911-153000", serveur="srv",
        artefacts=[{"role": "base", "format": "dump", "fichier": artefact.name}],
        empreintes=sha.name,
    )
    chemin_manifeste = tmp_path / "jeu.backup.json"
    chemin_manifeste.write_text(backup_manifest.en_json(manifeste), encoding="utf-8")
    artefact.write_bytes(b"apres")

    with pytest.raises(ValueError, match="empreinte incorrecte"):
        backup_manifest.verifier_jeu_local(str(chemin_manifeste))



# --------------------------------------------------------------------------- #
#        Paquets complets / partiels (relecture du 21/12/2026)                #
# --------------------------------------------------------------------------- #
def test_paquet_partiel_hors_rotation_et_hors_fraicheur():
    import fnmatch as _fn
    from core import backup_manifest as bm
    complet = bm.nom_paquet("app", "20261221-043000")
    partiel = bm.nom_paquet_partiel("app", "20261221-120000")
    assert partiel.endswith(bm.SUFFIXE_PAQUET)
    assert _fn.fnmatch(complet, bm.motif_paquet("app"))
    assert not _fn.fnmatch(partiel, bm.motif_paquet("app"))
    assert bm.est_paquet_complet(complet, "app")
    assert not bm.est_paquet_complet(partiel, "app")
    assert not bm.est_paquet_complet("app_20261221-043000.tar.gz", "app")
    assert not bm.est_paquet_complet(complet, "ap")
