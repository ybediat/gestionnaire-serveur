"""Trouver la base d'une application et essayer de la lire (coffre hors-site)."""
import os

from core import coffre_bases as cb
from core import coffre_etat as ce
from core import coffre_restic as cr

_FIXTURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "coffre_conteneurs_bases.txt")


def _conteneurs(texte=None):
    if texte is None:
        with open(_FIXTURE, encoding="utf-8") as f:
            texte = f.read()
    return cb.lire_conteneurs(texte)


def test_wordpress_trouve_sa_base_et_sa_variable():
    reperage = cb.reperer(_conteneurs(), "wordpress")
    assert ce.bases_en_texte(reperage.bases) == "mariadb wordpress-db root MYSQL_ROOT_PASSWORD"
    assert reperage.remarques == ()
    assert "« wordpress-db » (MariaDB)" in cb.resume(reperage)


def test_postgres_prend_le_compte_du_conteneur():
    bases = cb.reperer(_conteneurs(), "nextcloud").bases
    assert ce.bases_en_texte(bases) == "postgres postgres-nextcloud"
    # La ligne écrite se relit à l'identique.
    element = ce.nouvel_element(libelle="N", conteneur="nextcloud", chemins_texte="/d", mode="",
                                bases_texte=ce.bases_en_texte(bases))
    assert element.bases == bases


def test_seuls_les_noms_de_variables_sortent():
    cmd = cb.build_reperer_bases_cmd()
    assert 'index (split . "=") 0' in cmd and "json" not in cmd


def test_base_d_une_autre_stack_signalee_mais_jamais_prise():
    lus = _conteneurs("/app|site:1|app|true|bdd |PATH\n/pg|postgres:17|bdd|true|bdd |PGDATA\n")
    reperage = cb.reperer(lus, "app")
    assert reperage.bases == () and "pg" in reperage.remarques[0]


def test_moteurs():
    assert cb.moteur("ghcr.io/immich-app/postgres:14-vectorchord@sha256:ab") == "postgres"
    assert cb.moteur("lscr.io/linuxserver/mariadb:latest") == "mariadb"
    assert cb.moteur("registre:5000/mariadb:11") == "mariadb"
    # Anciennes bases d'Immich (relecture bêta F5).
    assert cb.moteur("tensorchord/pgvecto-rs:pg14-v0.2.0") == "postgres"
    assert cb.moteur("tensorchord/vchord-postgres:pg16-v0.3.0") == "postgres"
    for image in ("prometheuscommunity/postgres-exporter", "phpmyadmin:5", "redis:7", "wordpress:7", ""):
        assert cb.moteur(image) == ""


def test_mysql_dit_clairement_non_gere():
    lus = _conteneurs("/a|x|p|true|n |PATH\n/b|mysql:8|p|true|n |MYSQL_ROOT_PASSWORD\n")
    reperage = cb.reperer(lus, "a")
    assert reperage.bases == () and "MySQL" in reperage.remarques[0]


def test_mariadb_sans_variable_connue_previent():
    lus = _conteneurs("/a|x|p|true|n |PATH\n/b|mariadb:11|p|true|n |MARIADB_ROOT_PASSWORD_FILE\n")
    reperage = cb.reperer(lus, "a")
    assert reperage.bases[0].mdp_env == "" and reperage.remarques


def test_essai_meme_commande_que_l_envoi_sans_les_donnees():
    maria = cr.BaseCoffre("mariadb", "db", "root", "MYSQL_ROOT_PASSWORD")
    essai = cb.build_essai_base_cmd(maria)
    assert essai.endswith("> /dev/null") and "--no-data" in essai
    assert essai.replace(" --no-data", "") == cr.commande_dump(maria) + " > /dev/null"
    assert "--schema-only" in cb.build_essai_base_cmd(cr.BaseCoffre("postgres", "pg"))
    assert "--schema-only" not in cr.commande_dump(cr.BaseCoffre("postgres", "pg"))


def test_echecs_expliques_sans_sortie_brute():
    maria = cr.BaseCoffre("mariadb", "db", "root", "X")
    for sortie, attendu in (
        ("mariadb-dump: Got error: 1045: \"Access denied for user 'root'\"", "« X »"),
        ("Error response from daemon: No such container: db", "n'existe pas"),
        ("Error response from daemon: container 12ab is not running", "en marche"),
        ("sh: 1: mariadb-dump: not found", "outil"),
        ("mystère total", "sans raison connue"),
    ):
        phrase = cb.expliquer_echec_base(maria, sortie)
        assert attendu in phrase and sortie not in phrase


def test_echec_d_envoi_d_une_base_donne_la_cause():
    sortie = "\n".join((
        f"{ce._SECTION} elements.json",
        '{"format": 1, "elements": [{"id": "wp", "libelle": "WP", "bases": '
        '[{"type": "mariadb", "conteneur": "wp-db", "utilisateur": "root", "mdp_env": "FAUX"}]}]}',
        f"{ce._SECTION} dernier-envoi.jsonl",
        '{"element": "wp", "partie": "base-mariadb-wp-db", "code": 1, "fin": 1}',
        f"{ce._SECTION} erreur-base derniere-nuit-wp-base-mariadb-wp-db.err",
        "Got error: 1045: Access denied for user 'root'@'localhost'", ""))
    phrase, niveau = ce.lignes_derniere_nuit(ce.lire_etat(sortie))[0]
    assert niveau == "probleme" and "« FAUX »" in phrase and "localhost" not in phrase


def test_fichier_de_reglage_monte_seul_n_est_pas_un_dossier():
    assert ce.proposer_chemins("/var/www/html\n/usr/local/etc/php/conf.d/uploads.ini\n") == [
        "/var/www/html"]
