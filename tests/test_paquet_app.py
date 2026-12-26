"""Tests de la brique 74 (emporter/importer une application) — sans Qt.

Deux garanties tiennent tout le reste : le manifeste se relit EXACTEMENT tel
qu'il a été écrit (c'est lui qui dit dans quel conteneur restaurer sur l'autre
serveur), et l'archive des fichiers de stack n'emporte jamais un dossier de
données — quel que soit son nom.
"""
import shutil
import subprocess

import pytest

from core import paquet_app
from core.backup_config import build_archive_stack_cmd
from core.backup_sources import (
    ArchiveSpec,
    BaseMariaSpec,
    BaseSpec,
    SourceSauvegarde,
    conteneurs_requis,
)

_TS = "20260906-193556"
_SOURCE = SourceSauvegarde(
    id="wordpress", libelle="WordPress",
    archive=ArchiveSpec(conteneur="wordpress", chemins=".", base="/var/www/html"),
    base_maria=BaseMariaSpec(conteneur="wordpress-db"),
)


def _manifeste():
    return paquet_app.construire_manifeste(
        _SOURCE, ts=_TS, serveur="admin@192.168.1.20",
        dossier_stack="/opt/stacks/wordpress",
        images={"wordpress": "wordpress:6-apache", "wordpress-db": "mariadb:11"},
        fichiers={"donnees": f"wordpress_{_TS}.tar.gz",
                  "base": f"maria-all_{_TS}.sql.gz",
                  "stack": paquet_app.nom_stack_archive("wordpress", _TS)},
    )


# ------------------------------------------------------------- le manifeste
def test_manifeste_aller_retour_conserve_la_source():
    # LE test de la brique : ce qui est écrit sur la clé doit se relire à
    # l'identique, sinon la restauration viserait le mauvais conteneur.
    relu = paquet_app.lire_manifeste(paquet_app.manifeste_json(_manifeste()))
    assert relu is not None
    source = paquet_app.source_du_manifeste(relu)
    assert source == _SOURCE


def test_manifeste_ne_contient_aucune_valeur_de_secret():
    texte = paquet_app.manifeste_json(_manifeste())
    # Le NOM de la variable voyage (c'est une référence), jamais sa valeur.
    assert "MYSQL_ROOT_PASSWORD" in texte
    assert "password" not in texte.lower().replace("mysql_root_password", "")


def test_manifeste_refuse_ce_qu_il_ne_comprend_pas():
    assert paquet_app.lire_manifeste("") is None
    assert paquet_app.lire_manifeste("pas du json") is None
    assert paquet_app.lire_manifeste('{"format": "autre chose", "version": 1}') is None
    # Version future : on ne lit pas de travers un paquet écrit par plus récent
    # que soi — on restaure derrière ce fichier.
    futur = _manifeste()
    futur["version"] = paquet_app.VERSION + 1
    assert paquet_app.lire_manifeste(paquet_app.manifeste_json(futur)) is None
    # Source illisible = manifeste refusé (rien à cibler).
    sans = _manifeste()
    sans["source"] = "pas un objet"
    assert paquet_app.lire_manifeste(paquet_app.manifeste_json(sans)) is None


@pytest.mark.parametrize("id_dangereux", ["../piege", "a/b", "-option", "Majuscule"])
def test_manifeste_refuse_un_id_dangereux(id_dangereux):
    manifeste = _manifeste()
    manifeste["source"]["id"] = id_dangereux
    assert paquet_app.lire_manifeste(paquet_app.manifeste_json(manifeste)) is None


@pytest.mark.parametrize("nom", ["../etc/passwd", "/etc/passwd", "-option", "a/b.gz"])
def test_manifeste_refuse_un_nom_de_fichier_dangereux(nom):
    manifeste = _manifeste()
    manifeste["fichiers"]["donnees"] = nom
    assert paquet_app.lire_manifeste(paquet_app.manifeste_json(manifeste)) is None


def test_fichiers_du_paquet_sans_le_manifeste_lui_meme():
    fichiers = paquet_app.fichiers_du_paquet(_manifeste())
    assert fichiers == [f"wordpress_{_TS}.tar.gz", f"maria-all_{_TS}.sql.gz",
                        f"wordpress_{_TS}.stack.tar.gz"]
    # Le manifeste reste sur le support : il n'a rien à faire dans la
    # destination de sauvegarde, où il ressemblerait à une sauvegarde.
    assert not any(f.endswith(paquet_app.SUFFIXE_MANIFESTE) for f in fichiers)


def test_manifeste_accepte_et_verifie_le_nom_des_empreintes():
    manifeste = paquet_app.construire_manifeste(
        _SOURCE, ts=_TS, serveur="serveur", dossier_stack="/opt/stacks/wordpress",
        images={}, fichiers=_manifeste()["fichiers"],
        empreintes=paquet_app.nom_empreintes("wordpress", _TS),
    )
    assert paquet_app.lire_manifeste(paquet_app.manifeste_json(manifeste)) is not None
    manifeste["empreintes"] = "../fausses.sha256"
    assert paquet_app.lire_manifeste(paquet_app.manifeste_json(manifeste)) is None


def test_id_et_ts_depuis_manifeste():
    assert paquet_app.id_et_ts_depuis_manifeste(
        paquet_app.nom_manifeste("wordpress", _TS)) == ("wordpress", _TS)
    assert paquet_app.id_et_ts_depuis_manifeste("autre.json") == ("", "")


# ------------------------------------------------------- lecture du serveur
def test_parse_inspect_stack():
    sortie = ("/wordpress|wordpress:6-apache|/opt/stacks/wordpress\n"
              "/wordpress-db|mariadb:11|/opt/stacks/wordpress\n")
    images, dossier = paquet_app.parse_inspect_stack(sortie)
    assert images == {"wordpress": "wordpress:6-apache", "wordpress-db": "mariadb:11"}
    assert dossier == "/opt/stacks/wordpress"


def test_parse_inspect_stack_sans_label_compose():
    # Conteneur créé sans Compose : pas de dossier de stack. L'appelant DEMANDE
    # alors le dossier plutôt que de supposer `<stacks_dir>/<id>`.
    images, dossier = paquet_app.parse_inspect_stack("/vieux|nginx:latest|\n")
    assert images == {"vieux": "nginx:latest"} and dossier == ""


def test_lister_paquets_sans_pipe():
    # Même leçon que la brique 73 : le code retour doit rester celui de `find`.
    cmd = paquet_app.build_lister_paquets_cmd("/mnt/transport")
    assert "|" not in cmd.replace("%T@|%s|%p", "") or "sort" not in cmd
    assert "sort" not in cmd
    assert "'*.manifest.json'" in cmd


# ------------------------------------------------------------- les commandes
def test_copier_paquet_cree_le_dossier_et_garde_le_support():
    cmd = paquet_app.build_copier_paquet_cmd(
        ["/mnt/transport/wordpress/a.tar.gz", "/mnt/transport/wordpress/b.sql.gz"],
        "/srv/backups/wordpress",
    )
    assert cmd.startswith("mkdir -p /srv/backups/wordpress && test ! -L ")
    assert "test ! -e /srv/backups/wordpress/a.tar.gz" in cmd
    assert "cp -- " in cmd and ".import-part" in cmd and "mv -- " in cmd
    # Le support est copié, jamais déplacé. Le seul `mv` publie atomiquement la
    # copie temporaire déjà placée dans la destination.
    assert "mv -- /mnt/transport" not in cmd
    with pytest.raises(ValueError):
        paquet_app.build_copier_paquet_cmd([], "/srv/backups/wordpress")


def test_empreintes_et_verification_du_paquet_sont_construites_sans_secret():
    fichiers = [f"/mnt/transport/wordpress/wordpress_{_TS}.tar.gz"]
    empreintes = f"/mnt/transport/wordpress/wordpress_{_TS}.sha256"
    cmd = paquet_app.build_ecrire_empreintes_cmd(
        "/mnt/transport/wordpress", fichiers, empreintes,
    )
    assert "sha256sum --" in cmd and ".part" in cmd and "mv --" in cmd
    verifier = paquet_app.build_verifier_paquet_cmd(
        fichiers,
        f"/mnt/transport/wordpress/wordpress_{_TS}.stack.tar.gz",
        "wordpress",
        empreintes,
    )
    assert "gzip -t" in verifier
    assert "sha256sum -c" in verifier
    assert "tar tzf" in verifier and "tar tvzf" in verifier
    espace = paquet_app.build_verifier_espace_cmd(
        fichiers, "/srv/backups",
    )
    assert "stat -c %s" in espace and "df -PB1" in espace
    assert "Espace libre insuffisant" in espace


def test_deplier_stack_sauvegarde_l_existant_et_ne_vise_qu_un_membre():
    cmd = paquet_app.build_deplier_stack_cmd(
        "/mnt/transport/wordpress/wordpress_x.stack.tar.gz", "/opt/stacks",
        "wordpress", _TS,
    )
    assert cmd.startswith("sudo sh -c ")          # /opt/stacks appartient à root
    assert f'cp -a -- "$f" "$f.bak-{_TS}"' in cmd    # filet, comme la brique 70
    assert cmd.rstrip("'").endswith("tar xzf /mnt/transport/wordpress/"
                                    "wordpress_x.stack.tar.gz wordpress")
    # Un nom de stack n'est jamais un chemin : rien ne peut sortir de stacks_dir.
    for mauvais in ("../etc", "a/b", "", "-rf"):
        with pytest.raises(ValueError):
            paquet_app.build_deplier_stack_cmd("/a.tar.gz", "/opt/stacks", mauvais, _TS)


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh absent")
def test_deplier_stack_garde_une_copie_de_tout_fichier_remplace(tmp_path):
    """Exécuté pour de vrai : un `Caddyfile` est protégé comme un `.env`, et
    un fichier que l'archive ne contient pas n'est pas touché."""
    neuf = tmp_path / "neuf" / "web"
    neuf.mkdir(parents=True)
    ancien = tmp_path / "stacks" / "web"
    ancien.mkdir(parents=True)
    for nom in (".env", "Caddyfile", "mon fichier.conf"):
        (neuf / nom).write_text("neuf", encoding="utf-8")
        (ancien / nom).write_text("ancien", encoding="utf-8")
    (ancien / "a-moi.txt").write_text("ancien", encoding="utf-8")
    subprocess.run(["sh", "-c", "tar czf ../p.stack.tar.gz web"], cwd=tmp_path / "neuf", check=True)
    cmd = paquet_app.build_deplier_stack_cmd("../p.stack.tar.gz", "stacks", "web", _TS)
    res = subprocess.run(["sh", "-c", cmd.removeprefix("sudo ")], cwd=tmp_path,
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    for nom in (".env", "Caddyfile", "mon fichier.conf"):
        assert (ancien / nom).read_text(encoding="utf-8") == "neuf"
        assert (ancien / f"{nom}.bak-{_TS}").read_text(encoding="utf-8") == "ancien"
    assert not (ancien / f"a-moi.txt.bak-{_TS}").exists()
    # Archive illisible : rien n'est touché.
    (tmp_path / "p.stack.tar.gz").write_bytes(b"pas une archive")
    (ancien / ".env").write_text("actuel", encoding="utf-8")
    res = subprocess.run(["sh", "-c", cmd.removeprefix("sudo ")], cwd=tmp_path, capture_output=True)
    assert res.returncode != 0
    assert (ancien / ".env").read_text(encoding="utf-8") == "actuel"


def test_lister_paquets_dossier_absent_ou_illisible():
    assert paquet_app.build_lister_paquets_cmd("/mnt/a").startswith("find ")
    permis = paquet_app.build_lister_paquets_cmd("/mnt/a", absent_permis=True)
    assert permis.startswith("[ -e /mnt/a ] || exit 0; find ")


def test_archive_stack_ne_prend_que_la_racine_du_dossier():
    cmd = build_archive_stack_cmd("/opt/stacks", "wordpress",
                                  "/mnt/transport/wordpress/x.stack.tar.gz")
    # `-maxdepth 1 -type f` : les dossiers de données (data/, db/, quel que soit
    # leur nom) sont exclus PAR CONSTRUCTION, pas par une liste d'exclusions.
    assert "-maxdepth 1 -type f" in cmd
    assert "umask 077" in cmd
    # Aucun fichier de configuration trouvé = échec net (code 3), jamais une
    # archive vide qui réussit (leçon de la brique 73).
    assert "exit 3" in cmd
    # Le code retour est celui de tar, pas d'un maillon de pipeline.
    assert "| tar" not in cmd and "RC=$?" in cmd


# --------------------------------------------------- ce qu'on dit à l'import
def test_alertes_migration_signale_une_image_differente():
    alertes = paquet_app.alertes_migration(_manifeste(), {"wordpress-db": "mariadb:10"})
    assert any("mariadb:11" in a and "mariadb:10" in a for a in alertes)


def test_alertes_migration_sans_image_locale_ne_parle_pas_des_images():
    # Application pas encore installée ici : rien à comparer, on n'invente pas.
    alertes = paquet_app.alertes_migration(_manifeste(), {})
    assert not any("Image différente" in a for a in alertes)


def test_alertes_migration_comptes_de_base_seulement_si_base():
    avec_base = paquet_app.alertes_migration(_manifeste(), {})
    assert any("COMPTES de la base" in a for a in avec_base)
    sans_base = paquet_app.construire_manifeste(
        SourceSauvegarde(id="vaultwarden", libelle="Vaultwarden",
                         archive=ArchiveSpec(conteneur="vaultwarden", chemins=".", base="/data")),
        ts=_TS, serveur="s", dossier_stack="/opt/stacks/vaultwarden",
        images={}, fichiers={"donnees": f"vaultwarden_{_TS}.tar.gz"},
    )
    assert not any("COMPTES de la base" in a
                   for a in paquet_app.alertes_migration(sans_base, {}))


def test_alertes_migration_paquet_sans_pile_le_dit_et_ne_promet_pas_le_env():
    # Paquet du coffre hors-site : données et base, ni compose ni .env.
    sans_pile = paquet_app.construire_manifeste(
        _SOURCE, ts=_TS, serveur="coffre", dossier_stack="/wordpress", images={},
        fichiers={"donnees": f"wordpress_{_TS}.tar.gz", "base": f"maria-all_{_TS}.sql.gz"},
    )
    alertes = paquet_app.alertes_migration(sans_pile, {})
    assert any("ni compose ni .env" in a for a in alertes)
    assert not any("voyage dans ce paquet" in a for a in alertes)
    # Avec la pile, le texte d'origine reste.
    assert any("voyage dans ce paquet" in a
               for a in paquet_app.alertes_migration(_manifeste(), {}))
    assert not any("ni compose ni .env" in a
                   for a in paquet_app.alertes_migration(_manifeste(), {}))


def test_resume_paquet_dit_l_origine():
    texte = paquet_app.resume_paquet(_manifeste(), "/mnt/transport/wordpress/m.json")
    assert "WordPress" in texte
    assert "admin@192.168.1.20" in texte
    assert "/opt/stacks/wordpress" in texte


# ------------------------------------------- conteneurs d'une source (74)
def test_conteneurs_requis_couvre_toutes_les_composantes():
    source = SourceSauvegarde(
        id="x", libelle="X",
        archive=ArchiveSpec(conteneur="app"),
        base=BaseSpec(conteneur="pg"),
        base_maria=BaseMariaSpec(conteneur="app"),   # doublon : dédupliqué
    )
    assert conteneurs_requis(source) == ["app", "pg"]
    # La source « configuration » (chemins de l'hôte) n'a aucun conteneur :
    # elle ne s'emporte pas comme une application.
    assert conteneurs_requis(SourceSauvegarde(id="configuration", libelle="C")) == []
