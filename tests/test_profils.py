"""Tests de la brique 16 (Profils de serveurs) — logique pure, sans Qt.

Couvre : migration v1 → v2 (répartition des clés, marqueur secrets_v1, copie de
sûreté, déplacement des données locales), routage get/set, bascule de profil,
création/duplication, suppression, validation des noms, namespacing des secrets
du coffre et sa migration idempotente, et les chemins de données par profil.
"""
import json
import os

import pytest

from core.config import Config
from core.fichiers_proteges import lire_json
from core.pg_accounts import pg_accounts_json_path
from core.profils import (
    GLOBAL_DEFAULTS,
    PROFIL_DEFAULTS,
    migrer_v1,
    nouveau_id,
    secret_key,
    valider_nom,
)
from core.services_perso import services_json_path
from core.vault import Vault


def _ecrire(path, donnees):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(donnees, fh)


def _config_v1(tmp_path, **extra):
    """Écrit un config.json version 1 (plat) et retourne son chemin."""
    path = str(tmp_path / "config.json")
    donnees = {"host": "10.0.0.5", "user": "admin", "stacks_dir": "/opt/stacks",
               "refresh_seconds": 42, "backup_warn_days": 3}
    donnees.update(extra)
    _ecrire(path, donnees)
    return path


# ============================================================== fonctions pures
def test_nouveau_id_est_court_et_unique():
    ids = {nouveau_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(len(i) == 8 for i in ids)


def test_secret_key_convention():
    assert secret_key("a1b2c3d4", "ssh_password") == "srv:a1b2c3d4:ssh_password"


def test_valider_nom():
    profils = [{"id": "aaa", "nom": "Mon serveur"}]
    assert valider_nom("Serveur 2", profils) == []
    assert valider_nom("", profils)
    assert valider_nom("   ", profils)
    assert valider_nom("mon serveur", profils)          # unicité insensible à la casse
    # Un profil ne se compare pas à lui-même (renommage).
    assert valider_nom("Mon serveur", profils, ignore_id="aaa") == []


def test_migrer_v1_repartit_les_cles():
    v2 = migrer_v1({"host": "10.0.0.5", "user": "admin", "refresh_seconds": 42,
                    "backup_warn_days": 3, "intrus": 1})
    assert v2["version"] == 2
    assert v2["global"]["refresh_seconds"] == 42
    assert v2["global"]["backup_warn_days"] == 3
    profil = v2["profils"][0]
    assert profil["nom"] == "Mon serveur"
    assert profil["host"] == "10.0.0.5"
    assert profil["user"] == "admin"
    assert profil["secrets_v1"] is True
    assert v2["profil_actif"] == profil["id"]
    # Les clés globales ne restent pas dans le profil, les inconnues sont perdues.
    assert "refresh_seconds" not in profil
    assert "intrus" not in profil
    # Les clés serveur non renseignées prennent leur défaut.
    assert profil["port"] == PROFIL_DEFAULTS["port"]


def test_les_deux_tables_de_defauts_sont_disjointes():
    assert not set(PROFIL_DEFAULTS) & set(GLOBAL_DEFAULTS)


# ================================================================== chargement
def test_migration_au_chargement_avec_copie_de_surete(tmp_path):
    path = _config_v1(tmp_path)
    cfg = Config(path)

    assert cfg.get("host") == "10.0.0.5"
    assert cfg.get("refresh_seconds") == 42
    assert cfg.nom_profil_actif() == "Mon serveur"
    assert os.path.exists(path + ".bak-v1")

    ecrit = lire_json(path)
    assert ecrit["version"] == 2
    assert ecrit["profils"][0]["host"] == "10.0.0.5"
    assert ecrit["global"]["refresh_seconds"] == 42


def test_migration_deplace_les_donnees_locales(tmp_path):
    path = _config_v1(tmp_path)
    _ecrire(str(tmp_path / "services.json"), [{"id": "x"}])
    _ecrire(str(tmp_path / "pg_accounts.json"), [{"id": "admin"}])

    cfg = Config(path)
    dossier = cfg.chemin_donnees_profil()
    assert os.path.exists(os.path.join(dossier, "services.json"))
    assert os.path.exists(os.path.join(dossier, "pg_accounts.json"))
    assert not os.path.exists(str(tmp_path / "services.json"))
    assert services_json_path(cfg) == os.path.join(dossier, "services.json")
    assert pg_accounts_json_path(cfg) == os.path.join(dossier, "pg_accounts.json")


def test_migration_idempotente(tmp_path):
    path = _config_v1(tmp_path)
    premier = Config(path)
    id_initial = premier.profil_actif_id()
    # Deuxième chargement : fichier déjà en v2, rien ne bouge.
    second = Config(path)
    assert second.profil_actif_id() == id_initial
    assert second.get("host") == "10.0.0.5"
    assert len(second.profils()) == 1


def test_fichier_absent_donne_un_profil_vierge(tmp_path):
    cfg = Config(str(tmp_path / "absent.json"))
    assert len(cfg.profils()) == 1
    assert cfg.nom_profil_actif() == "Mon serveur"
    assert cfg.get("host") == ""


def test_chargement_v2_existant(tmp_path):
    path = str(tmp_path / "config.json")
    _ecrire(path, {
        "version": 2,
        "profil_actif": "bbb",
        "global": {"refresh_seconds": 5},
        "profils": [
            {"id": "aaa", "nom": "Ancien", "host": "1.1.1.1"},
            {"id": "bbb", "nom": "Nouveau", "host": "2.2.2.2"},
        ],
    })
    cfg = Config(path)
    assert cfg.profil_actif_id() == "bbb"
    assert cfg.get("host") == "2.2.2.2"
    assert cfg.get("refresh_seconds") == 5
    assert [p["nom"] for p in cfg.profils()] == ["Ancien", "Nouveau"]
    assert not os.path.exists(path + ".bak-v1")   # v2 : aucune migration


def test_profil_actif_inconnu_retombe_sur_le_premier(tmp_path):
    path = str(tmp_path / "config.json")
    _ecrire(path, {"version": 2, "profil_actif": "zzz",
                   "profils": [{"id": "aaa", "nom": "Ancien", "host": "1.1.1.1"}]})
    cfg = Config(path)
    assert cfg.profil_actif_id() == "aaa"


# ====================================================================== routage
def test_routage_profil_et_global(tmp_path):
    path = str(tmp_path / "config.json")
    cfg = Config(path)
    cfg.set("host", "1.1.1.1")
    cfg.set("refresh_seconds", 30)

    ecrit = lire_json(path)
    assert ecrit["profils"][0]["host"] == "1.1.1.1"
    assert ecrit["global"]["refresh_seconds"] == 30
    assert "host" not in ecrit["global"]
    assert "refresh_seconds" not in ecrit["profils"][0]


def test_cle_inconnue_leve_keyerror(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    with pytest.raises(KeyError):
        cfg.get("cle_bidon")
    with pytest.raises(KeyError):
        cfg.set("cle_bidon", 1)


def test_activer_change_les_valeurs_lues(tmp_path):
    path = str(tmp_path / "config.json")
    cfg = Config(path)
    cfg.set("host", "1.1.1.1")
    premier = cfg.profil_actif_id()
    second = cfg.creer("Serveur 2")

    cfg.activer(second)
    assert cfg.get("host") == ""          # profil vierge
    cfg.set("host", "2.2.2.2")

    cfg.activer(premier)
    assert cfg.get("host") == "1.1.1.1"   # réglages du premier intacts
    # Le global ne bouge pas d'un profil à l'autre.
    cfg.set("refresh_seconds", 7)
    cfg.activer(second)
    assert cfg.get("refresh_seconds") == 7
    assert cfg.get("host") == "2.2.2.2"


def test_activer_id_inconnu(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    with pytest.raises(KeyError):
        cfg.activer("zzz")


# =============================================================== cycle de vie
def test_creer_duplique_les_reglages_pas_les_secrets(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    cfg.set("host", "1.1.1.1")
    cfg.set("stacks_dir", "/srv/stacks")
    source = cfg.profil_actif_id()

    copie = cfg.creer("Copie", depuis_id=source)
    cfg.activer(copie)
    assert cfg.get("host") == "1.1.1.1"
    assert cfg.get("stacks_dir") == "/srv/stacks"
    assert cfg.profil_actif_id() != source

    # Aucun secret ni marqueur ne se propage.
    profils = {p["id"]: p for p in cfg.profils()}
    assert "secrets_v1" not in profils[copie]
    # Les données locales ne sont pas copiées non plus.
    assert not os.path.exists(os.path.join(cfg.chemin_donnees(copie), "services.json"))


def test_creer_refuse_un_nom_en_double(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    with pytest.raises(ValueError):
        cfg.creer("Mon serveur")
    with pytest.raises(ValueError):
        cfg.creer("  ")


def test_renommer(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    actif = cfg.profil_actif_id()
    cfg.renommer(actif, "Serveur maison")
    assert cfg.nom_profil_actif() == "Serveur maison"
    # Se renommer à l'identique reste permis.
    cfg.renommer(actif, "Serveur maison")
    autre = cfg.creer("Autre")
    with pytest.raises(ValueError):
        cfg.renommer(autre, "Serveur maison")


def test_supprimer_refuse_actif_et_dernier(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    actif = cfg.profil_actif_id()
    with pytest.raises(ValueError):
        cfg.supprimer(actif)          # dernier ET actif

    second = cfg.creer("Serveur 2")
    with pytest.raises(ValueError):
        cfg.supprimer(actif)          # toujours actif
    cfg.supprimer(second)
    assert [p["id"] for p in cfg.profils()] == [actif]


def test_chemins_de_donnees_suivent_le_profil(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    premier = cfg.profil_actif_id()
    second = cfg.creer("Serveur 2")

    chemin_premier = services_json_path(cfg)
    cfg.activer(second)
    chemin_second = services_json_path(cfg)
    assert chemin_premier != chemin_second
    assert premier in chemin_premier and second in chemin_second
    assert os.path.isdir(cfg.chemin_donnees_profil())


# ================================================= secrets namespacés (coffre)
class _FauxVault(Vault):
    """Vrai coffre, mais en mémoire : ni crypto ni fichier, juste le namespacing."""

    def __init__(self, config, secrets=None):
        super().__init__(config)          # ne calcule que des chemins
        self._fernet = object()           # « déverrouillé » sans dériver de clé
        self._secrets = dict(secrets or {})

    def _write_secrets(self):
        pass                              # aucune écriture disque dans les tests


def test_secrets_namespaces_par_profil(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    premier = cfg.profil_actif_id()
    second = cfg.creer("Serveur 2")
    vault = _FauxVault(cfg)

    vault.set_secret("ssh_password", "motdepasse-1")
    cfg.activer(second)
    assert vault.get_secret("ssh_password") is None     # cloisonné
    vault.set_secret("ssh_password", "motdepasse-2")
    cfg.activer(premier)
    assert vault.get_secret("ssh_password") == "motdepasse-1"

    assert vault._secrets[secret_key(premier, "ssh_password")] == "motdepasse-1"
    assert vault._secrets[secret_key(second, "ssh_password")] == "motdepasse-2"


def test_migration_des_secrets_v1_idempotente(tmp_path):
    path = _config_v1(tmp_path)
    cfg = Config(path)
    profil = cfg.profil_actif_id()
    vault = _FauxVault(cfg, {
        "ssh_password": "secret",
        "disk_passphrase": "passe",
        "console_history": "[]",
        "pg_password:admin": "pg",
        "autre_chose": "intact",
    })

    vault._migrer_secrets_v1()
    assert vault._secrets[secret_key(profil, "ssh_password")] == "secret"
    assert vault._secrets[secret_key(profil, "pg_password:admin")] == "pg"
    assert "ssh_password" not in vault._secrets
    assert vault._secrets["autre_chose"] == "intact"    # clé inconnue non touchée
    assert cfg.profil_actif_secrets_v1() is False

    # Deuxième passage : plus de marqueur, rien ne bouge.
    avant = dict(vault._secrets)
    vault._migrer_secrets_v1()
    assert vault._secrets == avant


def test_purger_profil_efface_ses_secrets(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    premier = cfg.profil_actif_id()
    second = cfg.creer("Serveur 2")
    vault = _FauxVault(cfg)

    vault.set_secret("ssh_password", "un")
    cfg.activer(second)
    vault.set_secret("ssh_password", "deux")
    cfg.activer(premier)

    vault.purger_profil(second)
    assert secret_key(second, "ssh_password") not in vault._secrets
    assert vault.get_secret("ssh_password") == "un"


def test_les_chemins_de_cle_du_pc_excluent_la_cle_de_replication():
    """La clé d'envoi vers le second serveur vit SUR LE SERVEUR (08/11/2026) :
    la compter parmi les clés de ce PC fausserait l'export, l'Audit et la fiche
    « Reprendre l'accès après avoir perdu son PC »."""
    from core.profils import CHAMPS_CHEMIN_CLE

    assert "backup_remote_key_path" not in CHAMPS_CHEMIN_CLE
    assert set(CHAMPS_CHEMIN_CLE) == {
        "key_path", "install_key_path", "install_second_key_path", "dropbear_key_path",
    }
