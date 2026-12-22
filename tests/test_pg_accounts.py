"""Tests de la brique 11 (comptes Postgres) — modèle pur, sans Qt.

Couvre : round-trip JSON, tolérance aux fichiers absents/corrompus, absence de
tout mot de passe dans le fichier persisté, validation (slug, unicité, champs
obligatoires), recherche, et la convention de clé de coffre.
"""
import json

from core.fichiers_proteges import lire_json
from core.pg_accounts import (
    PgAccount,
    charger,
    enregistrer,
    pg_accounts_json_path,
    slug_depuis,
    trouver,
    valider,
    vault_key,
)


class _FakeConfig:
    def __init__(self, path):
        self.path = path


def test_chemin_a_cote_du_config(tmp_path):
    cfg = _FakeConfig(str(tmp_path / "config.json"))
    assert pg_accounts_json_path(cfg) == str(tmp_path / "pg_accounts.json")


def test_vault_key_convention():
    assert vault_key("sauvegarde") == "pg_password:sauvegarde"


def test_round_trip(tmp_path):
    path = str(tmp_path / "pg_accounts.json")
    comptes = [
        PgAccount(id="sauvegarde", libelle="Compte de sauvegarde", user="backup", requiert_mdp=True),
        PgAccount(id="lecture", libelle="Lecture seule", user="ro", requiert_mdp=False),
    ]
    comptes[0].base_connexion = "postgres"
    comptes[1].base_connexion = "annuaire"
    enregistrer(path, comptes)
    relus = charger(path)
    assert [(c.id, c.libelle, c.user, c.requiert_mdp, c.base_connexion) for c in relus] == [
        ("sauvegarde", "Compte de sauvegarde", "backup", True, "postgres"),
        ("lecture", "Lecture seule", "ro", False, "annuaire"),
    ]


def test_base_connexion_defaut_postgres(tmp_path):
    """Un JSON hérité sans base_connexion se relit avec « postgres » par défaut."""
    path = tmp_path / "pg_accounts.json"
    path.write_text(
        json.dumps([{"id": "a", "libelle": "A", "user": "admin"}]), encoding="utf-8"
    )
    assert charger(str(path))[0].base_connexion == "postgres"


def test_le_fichier_ne_contient_jamais_de_mot_de_passe(tmp_path):
    """Garde-fou : le JSON persisté ne stocke que les métadonnées, jamais de secret.

    `mdp_env` est un NOM de variable d'environnement du conteneur, pas une
    valeur : sa présence dans le fichier ne révèle aucun mot de passe.
    """
    path = str(tmp_path / "pg_accounts.json")
    enregistrer(path, [PgAccount(id="c", libelle="C", user="u", requiert_mdp=True)])
    # Relecture par le module de fichiers protégés (brique 18) : sur un poste
    # Windows le JSON est enveloppé, ailleurs il est en clair — même contenu.
    data = lire_json(path)
    assert set(data[0].keys()) == {
        "id", "libelle", "user", "requiert_mdp", "base_connexion", "mdp_env"
    }
    assert "password" not in data[0] and "mot_de_passe" not in data[0]


def test_round_trip_mdp_env(tmp_path):
    path = str(tmp_path / "pg_accounts.json")
    enregistrer(path, [
        PgAccount(id="admin", libelle="Admin", user="admin",
                  requiert_mdp=True, mdp_env="POSTGRES_PASSWORD"),
    ])
    assert charger(path)[0].mdp_env == "POSTGRES_PASSWORD"


def test_mdp_env_defaut_vide_sur_json_herite(tmp_path):
    """Un JSON écrit avant l'ajout de mdp_env se relit avec une valeur vide."""
    path = tmp_path / "pg_accounts.json"
    path.write_text(
        json.dumps([{"id": "a", "libelle": "A", "user": "admin"}]), encoding="utf-8"
    )
    assert charger(str(path))[0].mdp_env == ""


def test_valider_mdp_env():
    # Nom invalide (métacaractères shell) → refusé.
    hostile = PgAccount(id="h", libelle="H", user="u", requiert_mdp=True,
                        mdp_env='X"; rm -rf /')
    assert any("variable" in e for e in valider([hostile]))
    # mdp_env sans requiert_mdp → incohérent, refusé.
    incoherent = PgAccount(id="i", libelle="I", user="u", requiert_mdp=False,
                           mdp_env="POSTGRES_PASSWORD")
    assert any("mot de passe" in e for e in valider([incoherent]))
    # Cas valide.
    ok = PgAccount(id="ok", libelle="OK", user="admin", requiert_mdp=True,
                   mdp_env="POSTGRES_PASSWORD")
    assert valider([ok]) == []


def test_charger_fichier_absent_ou_corrompu(tmp_path):
    assert charger(str(tmp_path / "absent.json")) == []
    mauvais = tmp_path / "pg_accounts.json"
    mauvais.write_text("{ pas du json", encoding="utf-8")
    assert charger(str(mauvais)) == []


def test_valider_ok():
    comptes = [PgAccount(id="sauvegarde", libelle="Sauvegarde", user="backup")]
    assert valider(comptes) == []


def test_valider_slug_invalide_et_champs_obligatoires():
    comptes = [PgAccount(id="Mauvais Id", libelle="", user="")]
    erreurs = valider(comptes)
    assert any("slug" in e for e in erreurs)
    assert any("libellé" in e for e in erreurs)
    assert any("utilisateur" in e for e in erreurs)


def test_valider_id_unique():
    comptes = [
        PgAccount(id="dup", libelle="A", user="a"),
        PgAccount(id="dup", libelle="B", user="b"),
    ]
    erreurs = valider(comptes)
    assert any("plusieurs comptes" in e for e in erreurs)


def test_slug_depuis_unique_et_normalise():
    assert slug_depuis("Compte de Sauvegarde", []) == "compte-de-sauvegarde"
    assert slug_depuis("  ", []) == "compte"
    assert slug_depuis("Sauvegarde", ["sauvegarde"]) == "sauvegarde-2"
    assert slug_depuis("Sauvegarde", ["sauvegarde", "sauvegarde-2"]) == "sauvegarde-3"


def test_trouver():
    comptes = [PgAccount(id="a", libelle="A", user="ua")]
    assert trouver(comptes, "a").user == "ua"
    assert trouver(comptes, "absent") is None
    assert trouver(comptes, "") is None
