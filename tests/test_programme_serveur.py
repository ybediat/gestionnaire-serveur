"""La fiche « Ce qui est programmé sur le serveur » : lue dans le vrai script."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from core import backup_sources as bs
from core import programme_serveur as ps
from modules.fiche_programme import texte_fiche
from modules.planificateur import (
    MARQUEUR,
    bloc_texte,
    comparer_programme,
    generer_script,
    script_a_jour,
)

DEST = SimpleNamespace(dir="/mnt/sauvegardes", kind="disque_externe", check_cmd="")
BASE = {
    "host": "192.168.1.20",
    "nextcloud_container": "nextcloud",
    "postgres_container": "postgres",
}
COPIE = {
    **BASE,
    "backup_remote_enabled": True, "backup_remote_host": "10.0.0.2",
    "backup_remote_port": 22, "backup_remote_user": "sauveur",
    "backup_remote_dir": "/srv/recues",
    "backup_remote_key_path": "/home/admin/.backup-distant/id_backup",
}


def _sources():
    return [
        bs.SourceSauvegarde(
            id="nextcloud", libelle="Nextcloud « l'équipe »", auto=True, copie_distante=True,
            maintenance="nextcloud", retention_archive=5, retention_base=5,
            archive=bs.ArchiveSpec("nextcloud", "config data"),
            base_maria=bs.BaseMariaSpec("nextcloud-db", "root", "MARIADB_ROOT_PASSWORD"),
        ),
        bs.SourceSauvegarde(
            id="vaultwarden", libelle="Vaultwarden", auto=True,
            archive=bs.ArchiveSpec("vaultwarden", "data", "/", mode="arret"),
        ),
    ]


def test_lit_les_applications_du_script():
    p = ps.lire_script(generer_script(COPIE, DEST, _sources(), []))
    assert p.destination == "/mnt/sauvegardes"
    assert [(s.id, s.libelle) for s in p.sources] == [
        ("nextcloud", "Nextcloud « l'équipe »"), ("vaultwarden", "Vaultwarden")]
    assert p.sources[0].garder == 5
    assert ps.decrire_contenu(p.sources[0].source) == "fichiers et base de données"
    assert ps.decrire_contenu(p.sources[1].source) == "fichiers"
    assert "10.0.0.2" in p.copie_vers
    assert p.copie_de == ("nextcloud",)
    assert p.commande_copie and not p.alerte_kuma


def test_un_autre_pc_par_une_autre_adresse_n_est_pas_un_ecart():
    """28/12/2026 : le second PC annonçait à tort une planification à refaire."""
    installe = generer_script(BASE, DEST, _sources(), [])
    ici = {**BASE, "host": "10.8.0.1"}
    assert installe != generer_script(ici, DEST, _sources(), [])
    assert comparer_programme(installe, ici, DEST, _sources(), []) == (ps.IDENTIQUE, [])
    assert script_a_jour(installe, ici, DEST, _sources(), []) is True


def test_un_texte_d_une_autre_version_n_est_pas_une_alerte():
    attendu = generer_script(BASE, DEST, _sources(), [])
    ancien = attendu.replace("set -u\n", "set -u\n: ancienne version\n", 1)
    assert ps.comparer(ancien, attendu) == (ps.AUTRE_VERSION, [])
    assert script_a_jour(ancien, BASE, DEST, _sources(), []) is True


@pytest.mark.parametrize("config, dest, change, attendu", [
    (BASE, DEST, lambda s: s[:1], "« Vaultwarden »"),
    (BASE, DEST, lambda s: [replace(s[0], retention_archive=9), s[1]], "garde 5 versions, 9"),
    (BASE, DEST, lambda s: [replace(s[0], base_maria=None), s[1]], "ce qui est copié"),
    (BASE, SimpleNamespace(dir="/srv/x", kind="interne", check_cmd=""), lambda s: s, "/srv/x"),
    (COPIE, DEST, lambda s: s, "second serveur"),
    ({**BASE, "kuma_push_url": "https://k.example/api/push/abc123"}, DEST, lambda s: s, "Kuma"),
])
def test_un_vrai_ecart_est_dit_en_clair(config, dest, change, attendu):
    installe = generer_script(BASE, DEST, _sources(), [])
    verdict, ecarts = comparer_programme(installe, config, dest, change(_sources()), [])
    assert verdict == ps.DIFFERENT
    assert any(attendu in e for e in ecarts), ecarts


def test_script_absent_ou_etranger():
    assert ps.lire_script("") is None
    assert ps.lire_script("#!/bin/sh\necho bonjour\n") is None
    assert ps.comparer("echo", generer_script(BASE, DEST, _sources(), [])) is None


def test_fiche_ne_confond_pas_illisible_et_rien_de_programme():
    assert "Pas encore lu" in texte_fiche(None, None, None, None, None, [], None)[0]
    assert "Aucune sauvegarde" in texte_fiche("", "", None, None, None, [], None)[0]
    cron = bloc_texte("0 3 * * 1,4 /bin/sh /home/admin/x.sh", MARQUEUR)
    assert "introuvable" in texte_fiche(cron, "", None, None, None, [], None)[0]
    script = generer_script(BASE, DEST, [replace(_sources()[1], libelle="A <b>")], [])
    fiche, ecarts = texte_fiche(cron, script, None, None, None, ["x"], ps.DIFFERENT)
    assert "03:00" in fiche and "A &lt;b&gt;" in fiche and "Différences" in ecarts
