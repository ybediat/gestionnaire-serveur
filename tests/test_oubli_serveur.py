"""tests/test_oubli_serveur.py — « Oublier ce serveur » (Réglages).

Logique pure, sans Qt : répartition des réglages conservés / oubliés, repérage des
clés d'hôte à retirer (comparaison normalisée), vidage du dossier du profil et
orchestration complète sur une config temporaire. Jamais le vrai dossier de données.
"""
import json
import os

import pytest

from core.config import Config
from core.fichiers_proteges import ecrire_json, lire_json
from core.oubli_serveur import (
    adresses_deverrouillage,
    adresses_ssh,
    coffre_bloque,
    normaliser_hote,
    normaliser_index,
    oublier_serveur_actif,
    retirer_entrees,
    vider_dossier_profil,
)
from core.profils import CHAMPS_CONSERVES, CHAMPS_OUBLIES, PROFIL_DEFAULTS


# ------------------------------------------------------------------ doubles
class _CoffreFactice:
    """Coffre minimal : mêmes méthodes que `core.vault.Vault` utilisées ici."""

    def __init__(self, actif=True, ouvert=True):
        self._actif, self._ouvert = actif, ouvert
        self.purges: list[str] = []

    def is_enabled(self):
        return self._actif

    def is_unlocked(self):
        return self._ouvert

    def purger_profil(self, profil_id):
        self.purges.append(profil_id)


def _config(tmp_path, **reglages) -> Config:
    config = Config(str(tmp_path / "config.json"))
    for cle, valeur in reglages.items():
        config.set(cle, valeur)
    return config


def _magasin(tmp_path, nom, contenu) -> str:
    chemin = str(tmp_path / nom)
    ecrire_json(chemin, contenu)
    return chemin


# ------------------------------------------------------------ répartition
def test_chaque_cle_de_profil_est_classee_une_seule_fois():
    """Une nouvelle clé serveur oblige à choisir : conservée ou oubliée."""
    assert set(CHAMPS_OUBLIES) | set(CHAMPS_CONSERVES) == set(PROFIL_DEFAULTS)
    assert not set(CHAMPS_OUBLIES) & set(CHAMPS_CONSERVES)
    assert len(CHAMPS_OUBLIES) == len(set(CHAMPS_OUBLIES))
    assert len(CHAMPS_CONSERVES) == len(set(CHAMPS_CONSERVES))


# ---------------------------------------------------------- normalisation
def test_normaliser_hote_ignore_casse_espaces_et_insecable():
    assert normaliser_hote("  Serveur.LOCAL ") == "serveur.local"
    assert normaliser_hote("192.168.1. 57") == "192.168.1.57"
    assert normaliser_hote("[::1]") == "::1"
    assert normaliser_hote(None) == ""


def test_normaliser_index_compare_hote_et_port():
    assert normaliser_index("Serveur.Local:22") == normaliser_index(" serveur.local :22")
    assert normaliser_index("a:22") != normaliser_index("a:2222")
    assert normaliser_index("::1:22") == normaliser_index("[::1]:22")


# --------------------------------------------------------------- adresses
def test_adresses_ssh_couvre_toutes_les_cibles_sans_doublon():
    profil = {
        "host": "10.0.0.5", "port": 22,
        "alt_host": "serveur.exemple.fr", "alt_port": 1312,
        "install_host": "10.0.0.5", "install_port": 22,       # doublon de host
        "install_second_host": "10.0.0.6", "install_second_port": 2222,
        "backup_remote_host": "", "backup_remote_port": 22,    # vide : ignoré
    }
    assert adresses_ssh(profil) == [
        ("10.0.0.5", 22), ("serveur.exemple.fr", 1312), ("10.0.0.6", 2222),
    ]


def test_adresses_deverrouillage_selon_le_port_dropbear():
    profil = {"host": "10.0.0.5", "alt_host": "", "dropbear_host": "", "dropbear_port": 0}
    assert adresses_deverrouillage(profil) == []               # non configuré
    profil["dropbear_port"] = 2222
    assert adresses_deverrouillage(profil) == [("10.0.0.5", 2222)]
    profil["dropbear_host"] = "10.0.0.9"
    assert adresses_deverrouillage(profil) == [("10.0.0.9", 2222), ("10.0.0.5", 2222)]


# ------------------------------------------------------- clés d'hôte
def test_retirer_entrees_ne_touche_que_les_adresses_visees(tmp_path):
    chemin = _magasin(tmp_path, "known_hosts.json", {
        "10.0.0.5:22": {"type": "ssh-ed25519", "key": "A"},
        "10.0.0.5:2222": {"type": "ssh-ed25519", "key": "VM"},   # autre port : gardé
        "autre.local:22": {"type": "ssh-ed25519", "key": "B"},
    })
    retirees = retirer_entrees(chemin, [("10.0.0.5", 22)])
    assert retirees == ["10.0.0.5:22"]
    assert set(lire_json(chemin)) == {"10.0.0.5:2222", "autre.local:22"}


def test_retirer_entrees_compare_de_facon_normalisee(tmp_path):
    chemin = _magasin(tmp_path, "known_hosts.json", {
        "Serveur.LOCAL:22": {"type": "t", "key": "A"},
        "10.0.0. 5:22": {"type": "t", "key": "B"},
    })
    retirees = retirer_entrees(chemin, [("serveur.local", 22), ("10.0.0.5", 22)])
    assert sorted(retirees) == sorted(["Serveur.LOCAL:22", "10.0.0. 5:22"])
    assert lire_json(chemin) == {}


def test_retirer_entrees_magasin_absent_ou_sans_adresse(tmp_path):
    assert retirer_entrees(str(tmp_path / "absent.json"), [("a", 22)]) == []
    chemin = _magasin(tmp_path, "k.json", {"a:22": {"type": "t", "key": "A"}})
    assert retirer_entrees(chemin, []) == []
    assert "a:22" in lire_json(chemin)


# ----------------------------------------------------- dossier du profil
def test_vider_dossier_profil_garde_le_dossier_et_efface_le_contenu(tmp_path):
    config = _config(tmp_path)
    dossier = config.chemin_donnees_profil()
    (open(os.path.join(dossier, "services.json"), "w")).close()
    os.makedirs(os.path.join(dossier, "sous"))
    assert vider_dossier_profil(config) is True
    assert os.path.isdir(dossier) and os.listdir(dossier) == []
    assert vider_dossier_profil(config) is False        # déjà vide


def test_vider_dossier_profil_ne_touche_pas_aux_autres_profils(tmp_path):
    config = _config(tmp_path)
    autre = config.creer("Autre")
    dossier_autre = config.chemin_donnees(autre)
    os.makedirs(dossier_autre)
    open(os.path.join(dossier_autre, "services.json"), "w").close()
    vider_dossier_profil(config)
    assert os.listdir(dossier_autre) == ["services.json"]


def test_vider_dossier_profil_refuse_un_id_vide(tmp_path):
    """Garde-fou : un id vide viserait `profils/` en entier."""
    config = _config(tmp_path)
    os.makedirs(config.dossier_profils(), exist_ok=True)
    config._data["profil_actif"] = ""        # état impossible en usage normal
    config._data["profils"][0]["id"] = ""
    with pytest.raises(ValueError):
        vider_dossier_profil(config)
    assert os.path.isdir(config.dossier_profils())


# ---------------------------------------------------------- réglages
def test_oublier_reglages_appris_garde_les_adresses_et_remet_le_reste(tmp_path):
    config = _config(
        tmp_path, host="10.0.0.5", port=2200, user="admin", key_path="/k/id",
        stacks_dir="/data/stacks", crypt_luks_uuid="abc", auto_backup_enabled=True,
        kuma_push_url="http://x/api/push/jeton", dropbear_port=2222,
        voies_parcours={"postgresql": "voie"},
    )
    modifiees = config.oublier_reglages_appris()
    assert set(modifiees) == {"crypt_luks_uuid", "auto_backup_enabled", "kuma_push_url",
                              "dropbear_port", "voies_parcours", "key_path"}
    assert config.get("host") == "10.0.0.5"
    assert config.get("port") == 2200
    assert config.get("user") == "admin"
    assert config.get("key_path") == ""                  # chemin de clé oublié
    assert config.get("stacks_dir") == "/data/stacks"
    assert config.get("crypt_luks_uuid") == ""
    assert config.get("voies_parcours") == {}
    assert config.oublier_reglages_appris() == []        # idempotent


def test_oublier_reglages_appris_oublie_les_chemins_de_cle_sans_toucher_aux_fichiers(tmp_path):
    cle = tmp_path / "id_test"
    cle.write_text("cle privee")
    config = _config(tmp_path, key_path=str(cle), install_key_path=str(cle),
                     install_second_key_path=str(cle), dropbear_key_path=str(cle),
                     backup_remote_key_path=str(cle))
    config.oublier_reglages_appris()
    for champ in ("key_path", "install_key_path", "install_second_key_path",
                  "dropbear_key_path", "backup_remote_key_path"):
        assert config.get(champ) == ""
    assert cle.read_text() == "cle privee"               # le fichier de clé reste


def test_oublier_reglages_appris_ne_partage_pas_le_dict_des_defauts(tmp_path):
    config = _config(tmp_path, voies_parcours={"a": "b"})
    config.oublier_reglages_appris()
    config.get("voies_parcours")["x"] = "y"              # modification en place
    assert PROFIL_DEFAULTS["voies_parcours"] == {}


def test_oublier_reglages_appris_est_persiste(tmp_path):
    config = _config(tmp_path, kuma_push_url="http://x")
    config.oublier_reglages_appris()
    assert Config(config.path).get("kuma_push_url") == ""


# ------------------------------------------------------- orchestration
def test_oublier_serveur_actif_bout_en_bout(tmp_path):
    config = _config(tmp_path, host="10.0.0.5", port=22, dropbear_port=2222,
                     crypt_luks_uuid="abc")
    profil_id = config.profil_actif_id()
    dossier = config.chemin_donnees_profil()
    with open(os.path.join(dossier, "evenements.json"), "w") as fh:
        json.dump([], fh)
    ssh = _magasin(tmp_path, "known_hosts.json", {
        "10.0.0.5:22": {"type": "t", "key": "A"}, "autre:22": {"type": "t", "key": "B"}})
    unlock = _magasin(tmp_path, "known_hosts_unlock.json", {
        "10.0.0.5:2222": {"type": "t", "key": "C"}})
    coffre = _CoffreFactice()

    resultat = oublier_serveur_actif(config, coffre, ssh, unlock)

    assert resultat.erreurs == []
    assert sorted(resultat.cles_hote) == ["10.0.0.5:22", "10.0.0.5:2222"]
    assert set(lire_json(ssh)) == {"autre:22"}
    assert lire_json(unlock) == {}
    assert coffre.purges == [profil_id]
    assert resultat.secrets_purges is True
    assert resultat.donnees_locales is True and os.listdir(dossier) == []
    assert set(resultat.reglages) == {"dropbear_port", "crypt_luks_uuid"}
    assert config.get("host") == "10.0.0.5"               # conservé


def test_oublier_serveur_actif_sans_coffre(tmp_path):
    config = _config(tmp_path, host="10.0.0.5")
    ssh = _magasin(tmp_path, "k.json", {})
    unlock = _magasin(tmp_path, "u.json", {})
    resultat = oublier_serveur_actif(config, None, ssh, unlock)
    assert resultat.erreurs == [] and resultat.secrets_purges is False


def test_oublier_serveur_actif_coffre_verrouille_continue_et_signale(tmp_path):
    config = _config(tmp_path, host="10.0.0.5", crypt_luks_uuid="abc")
    ssh = _magasin(tmp_path, "k.json", {"10.0.0.5:22": {"type": "t", "key": "A"}})
    unlock = _magasin(tmp_path, "u.json", {})
    coffre = _CoffreFactice(ouvert=False)
    resultat = oublier_serveur_actif(config, coffre, ssh, unlock)
    assert coffre.purges == [] and resultat.secrets_purges is False
    assert any("coffre" in erreur for erreur in resultat.erreurs)
    assert lire_json(ssh) == {}                           # les autres étapes ont eu lieu
    assert config.get("crypt_luks_uuid") == ""


def test_coffre_bloque():
    assert coffre_bloque(None) is False
    assert coffre_bloque(_CoffreFactice(actif=False, ouvert=False)) is False   # pas de coffre
    assert coffre_bloque(_CoffreFactice(actif=True, ouvert=False)) is True
    assert coffre_bloque(_CoffreFactice(actif=True, ouvert=True)) is False


def test_oubli_note_l_identifiant_du_fichier_d_etat(tmp_path):
    """Relecture du 14/12/2026 : à la connexion suivante, l'état remis à zéro
    remplace celui du serveur si c'est le même fichier qu'avant l'oubli."""
    config = _config(tmp_path, host="10.0.0.5", id_serveur="0123456789abcdef")
    ssh = _magasin(tmp_path, "k.json", {})
    unlock = _magasin(tmp_path, "u.json", {})
    oublier_serveur_actif(config, None, ssh, unlock)
    assert config.get("id_serveur") == ""
    # Pas de base synchronisée : révision inconnue, l'oubli ne forcera rien.
    assert Config(config.path).get("oubli_id_serveur") == "0123456789abcdef"


def test_oubli_note_la_revision_de_la_derniere_synchronisation(tmp_path):
    """Relecture 08af354 (M2) : la révision est lue dans la base AVANT que le
    dossier du profil soit vidé."""
    import os
    from core import etat_serveur as es
    from core.fichiers_proteges import ecrire_json
    config = _config(tmp_path, host="10.0.0.5", id_serveur="0123456789abcdef")
    ecrire_json(os.path.join(config.chemin_donnees_profil(), es.FICHIER_BASE),
                es.base_vers_json("0123456789abcdef", es.Instantane(), 9))
    oublier_serveur_actif(config, None, _magasin(tmp_path, "k.json", {}),
                          _magasin(tmp_path, "u.json", {}))
    assert Config(config.path).get("oubli_id_serveur") == "0123456789abcdef@9"


def test_oubli_sans_identifiant_ne_note_rien(tmp_path):
    config = _config(tmp_path, host="10.0.0.5")
    oublier_serveur_actif(config, None, _magasin(tmp_path, "k.json", {}),
                          _magasin(tmp_path, "u.json", {}))
    assert config.get("oubli_id_serveur") == ""
