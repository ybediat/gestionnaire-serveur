"""tests/test_postgres_page.py — fonctions pures de la page Postgres (brique 21).

Le module `modules/postgres.py` s'importe sans construire de widget : seules ses
fonctions pures sont testées ici (convention du projet — pas de test Qt).
"""
import pytest
from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal

from conftest import lire_fixture
from core.postgres_admin import parse_resultat
from modules.postgres import (
    PostgresPage,
    conteneurs_candidats,
    duree_lisible,
    peut_interrompre,
    resume_verdict,
    session_suspecte,
    tronquer_requete,
)


class _SshPage(QObject):
    state_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.appels = []

    def is_connected(self):
        return True

    def run_async(self, commande, callback, **kwargs):
        self.appels.append((commande, callback, kwargs))


class _PageConfig(dict):
    def __init__(self):
        super().__init__(postgres_container="postgres")
        self.path = "config-test-postgres.json"


def _page_postgres():
    services = SimpleNamespace(ssh=_SshPage(), config=_PageConfig(), vault=None)
    return PostgresPage(services), services.ssh


def test_changer_de_conteneur_invalide_les_donnees_et_actions(qapp):
    page, _ssh = _page_postgres()
    page._connecte = True
    page._bases = [["ancienne_base"]]
    page._roles = [["ancien_role"]]
    page._set_actions_enabled(True)
    generation = page._generation_cible

    page._combo_conteneur.setEditText("autre-postgres")

    assert page._generation_cible > generation
    assert not page._connecte
    assert page._bases == []
    assert page._roles == []
    assert all(not bouton.isEnabled() for bouton in page._btns_creer)
    assert "Cible modifiée" in page._etat.text()
    page.deleteLater()


def test_retour_asynchrone_ancienne_cible_est_ignore(qapp):
    page, ssh = _page_postgres()
    page._commande = lambda *_args, **_kwargs: ("commande-test", None)
    recus = []

    assert page._lancer("bases", recus.append)
    ancien_callback = ssh.appels[-1][1]
    page._on_cible_changee()
    ancien_callback(SimpleNamespace(exit_code=0, stdout="ancien", stderr=""))

    assert recus == []
    page.deleteLater()


class _Config:
    def __init__(self, conteneur="postgres"):
        self._conteneur = conteneur

    def get(self, cle, defaut=None):
        return self._conteneur if cle == "postgres_container" else defaut


class _Base:
    def __init__(self, conteneur):
        self.conteneur = conteneur


class _Source:
    def __init__(self, conteneur=None):
        self.base = _Base(conteneur) if conteneur else None


# ------------------------------------------------------ conteneurs candidats
def test_conteneurs_candidats_depuis_docker_ps():
    noms = conteneurs_candidats(lire_fixture("docker_ps.txt"), None, [])
    assert noms, "aucun conteneur Postgres trouvé dans la fixture docker_ps"
    assert all("nextcloud" != n for n in noms)


def test_conteneurs_candidats_fusionne_les_trois_provenances():
    ps = '{"Names":"pg-app","Image":"postgres:16","State":"running","Labels":""}'
    noms = conteneurs_candidats(
        ps, _Config("postgres-reglages"), [_Source("postgres-source"), _Source(None)]
    )
    assert noms == ["pg-app", "postgres-reglages", "postgres-source"]


def test_conteneurs_candidats_sans_doublon():
    ps = '{"Names":"pg","Image":"postgres:16","State":"running","Labels":""}'
    assert conteneurs_candidats(ps, _Config("pg"), [_Source("pg")]) == ["pg"]


def test_conteneurs_candidats_images_derivees():
    """PostGIS et TimescaleDB sont des images Postgres : les rater obligerait à
    saisir le nom à la main alors qu'on peut le proposer."""
    ps = (
        '{"Names":"gis","Image":"postgis/postgis:16-3.4","State":"running","Labels":""}\n'
        '{"Names":"ts","Image":"timescale/timescaledb:latest-pg16","State":"running","Labels":""}\n'
        '{"Names":"web","Image":"nginx:alpine","State":"running","Labels":""}'
    )
    assert conteneurs_candidats(ps, None, []) == ["gis", "ts"]


def test_conteneurs_candidats_sortie_vide():
    assert conteneurs_candidats("", None, []) == []
    assert conteneurs_candidats("nawak", None, None) == []


# ---------------------------------------------------------- durée et seuils
@pytest.mark.parametrize("secondes,attendu", [
    ("0", "0 s"), ("12", "12 s"), ("59", "59 s"),
    ("60", "1 min"), ("743", "12 min"), ("3599", "59 min"),
    ("3600", "1 h 00"), ("7380", "2 h 03"),
    ("-1", "—"), ("", "—"), ("abc", "—"), (None, "—"),
])
def test_duree_lisible(secondes, attendu):
    assert duree_lisible(secondes) == attendu


def test_session_suspecte_seulement_les_transactions_ouvertes():
    assert session_suspecte("idle in transaction", "743")
    assert not session_suspecte("idle in transaction", "12")
    # Une session `active` depuis longtemps fait peut-être un gros calcul :
    # la signaler serait du bruit.
    assert not session_suspecte("active", "99999")
    assert not session_suspecte("idle", "99999")
    assert not session_suspecte("", "743")


def test_session_suspecte_duree_illisible():
    assert not session_suspecte("idle in transaction", "—")
    assert not session_suspecte("idle in transaction", None)


def test_session_suspecte_seuil_ajustable():
    assert session_suspecte("idle in transaction", "60", seuil=60)
    assert not session_suspecte("idle in transaction", "59", seuil=60)


# ------------------------------------------------------------- présentation
def test_tronquer_requete():
    assert tronquer_requete("SELECT 1") == "SELECT 1"
    assert tronquer_requete("  SELECT\n  1\t2 ") == "SELECT 1 2"
    long = "x" * 500
    coupe = tronquer_requete(long)
    assert len(coupe) == 200 and coupe.endswith("…")
    assert tronquer_requete("") == ""
    assert tronquer_requete(None) == ""


def test_peut_interrompre():
    assert peut_interrompre("client backend") == (True, "")
    possible, motif = peut_interrompre("autovacuum launcher")
    assert not possible
    assert "autovacuum launcher" in motif and "relancerait" in motif
    # Type inconnu (version de PostgreSQL plus ancienne) : on ne bloque pas.
    assert peut_interrompre("")[0]


# --------------------------------------------- synthèse sur fixture réelle
def test_resume_verdict_sur_la_fixture_activite():
    lignes = parse_resultat(lire_fixture("pg_activite.txt"))
    texte = resume_verdict(lignes)
    assert "3 session(s) client sur 5 processus" in texte
    assert "1 transaction(s) laissée(s) ouverte(s)" in texte


def test_resume_verdict_cas_calmes():
    assert resume_verdict([]) == "Aucune session."
    saines = [["1", "db", "app", "idle", "10", "client backend", ""]]
    assert "laissée" not in resume_verdict(saines)


def test_la_fixture_contient_bien_un_processus_non_interruptible():
    """Croise les deux règles : la fixture doit produire au moins une ligne que
    l'interface grise, sinon le garde-fou n'est jamais exercé en simulation."""
    lignes = parse_resultat(lire_fixture("pg_activite.txt"))
    refus = [l for l in lignes if not peut_interrompre(l[5])[0]]
    assert refus, "aucun processus système dans la fixture"


# ============================================================================
#              PRÉPARATION D'UNE BASE MÉTIER (brique 64)
# ============================================================================
from modules.postgres import (  # noqa: E402
    motif_nom_pris,
    motif_refus_mot_de_passe,
    proprietaire_de,
    roles_modifiables,
    script_sans_effet,
)


def test_script_sans_effet():
    """RÉGRESSION (29/08/2026) : `psql -f -` sur une entrée vide n'exécute rien
    et rend 0. Sans ce filet, l'appli annonçait « Rôle créé » alors que le SQL
    n'était jamais arrivé jusqu'au conteneur (`docker exec` sans `-i`)."""
    assert script_sans_effet("")
    assert script_sans_effet("   \n  ")
    assert script_sans_effet(None)
    # psql écrit une étiquette par ordre exécuté : sa présence est la preuve
    # que le script a bien été lu.
    assert not script_sans_effet("CREATE ROLE\n")
    assert not script_sans_effet("CREATE ROLE\nCREATE DATABASE\nGRANT\n")

ROLES = parse_resultat(lire_fixture("pg_roles.txt"))
BASES = parse_resultat(lire_fixture("pg_bases.txt"))
SCHEMAS = parse_resultat(lire_fixture("pg_schemas.txt"))


def test_roles_modifiables_ecarte_les_superutilisateurs():
    """Le refus de la fiche `mot_de_passe_role` : le mot de passe de `postgres`
    vit aussi dans le .env du compose, le changer ici seulement désynchronise
    les deux sans aucune erreur visible."""
    noms = roles_modifiables(ROLES)
    assert "postgres" not in noms
    assert noms == ["metier_app", "metier_lecture", "nextcloud"]


def test_roles_modifiables_sur_une_liste_vide_ou_courte():
    assert roles_modifiables([]) == []
    assert roles_modifiables([[""], ["app"]]) == ["app"]


def test_motif_refus_mot_de_passe():
    assert motif_refus_mot_de_passe("metier_app", ROLES) == ""
    assert "superutilisateur" in motif_refus_mot_de_passe("postgres", ROLES)
    assert motif_refus_mot_de_passe("", ROLES)
    # Un rôle absent de la lecture serveur est refusé plutôt que tenté : la
    # liste du dialogue ne doit pas être la seule barrière.
    assert motif_refus_mot_de_passe("inconnu", ROLES)


def test_proprietaire_de_base_et_de_schema():
    """Le propriétaire est LU, jamais saisi : c'est le seul paramètre vraiment
    piégeux d'un ALTER DEFAULT PRIVILEGES (fiche `privileges_par_defaut`)."""
    assert proprietaire_de("metier", BASES) == "metier_app"
    assert proprietaire_de("facturation", SCHEMAS) == "metier_app"
    assert proprietaire_de("inexistante", BASES) == ""
    assert proprietaire_de("metier", [["metier"]]) == ""


def test_motif_nom_pris():
    """L'appli ne supprimant jamais rien, un assistant qui échoue à mi-course
    laisserait un rôle créé sans sa base : on refuse avant de commencer."""
    bases = [ligne[0] for ligne in BASES]
    assert motif_nom_pris("nextcloud", bases, "La base")
    assert motif_nom_pris("neuve", bases, "La base") == ""
    assert motif_nom_pris("", bases, "La base") == ""
    assert "un par un" in motif_nom_pris("metier", bases, "La base")


def test_mot_de_passe_postgres_oublie_a_la_deconnexion(qapp):
    """Comme le mot de passe sudo : rien ne survit à la session, ni à un
    changement de profil où le même identifiant de compte vise un autre serveur."""
    page, ssh = _page_postgres()
    page._pw_cache["compte-app"] = "secret"

    ssh.state_changed.emit("connecté")
    assert page._pw_cache == {"compte-app": "secret"}

    ssh.state_changed.emit("déconnecté")
    assert page._pw_cache == {}
    page.deleteLater()


def test_set_params_preselectionne_le_conteneur_sans_rien_lancer(qapp):
    """Envoi depuis la fiche d'une application : cible choisie, rien d'exécuté."""
    from core.ssh import CommandResult

    page, ssh = _page_postgres()
    page._connecte = True
    page.set_params(conteneur="paperless-db")

    assert page._conteneur() == "paperless-db"
    assert not page._connecte
    assert "Se connecter" in page._etat.text()
    assert ssh.appels == []

    # La liste des conteneurs arrive après coup : la demande l'emporte sur le
    # conteneur mémorisé, puis est consommée.
    # (faux QSettings : ne jamais toucher aux réglages réels du poste)
    page._settings = SimpleNamespace(value=lambda _cle, _defaut=None: "ancien-pg")
    page._on_docker_ps(CommandResult(0, "", "", 0.1), page._generation_cible)
    assert page._conteneur() == "paperless-db"
    assert page._conteneur_demande == ""

    # Même cible : la connexion en cours n'est pas perdue.
    page._connecte = True
    page.set_params(conteneur="paperless-db")
    assert page._connecte
    page.deleteLater()
