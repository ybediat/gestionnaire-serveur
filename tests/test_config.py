"""Tests de core.config : défauts, set/save/reload, clés inconnues."""
import json

import pytest

from core.config import CONFIG_DEFAULTS, Config
from core.fichiers_proteges import lire_json


def test_defauts(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    assert cfg.get("port") == 22
    assert cfg.get("user") == "root"
    assert cfg.get("stacks_dir") == "/opt/stacks"
    assert cfg.get("backup_warn_days") == 7
    # Tous les défauts sont accessibles.
    for key in CONFIG_DEFAULTS:
        assert cfg.get(key) == CONFIG_DEFAULTS[key]


def test_cle_inconnue_leve_keyerror(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    with pytest.raises(KeyError):
        cfg.get("cle_bidon")
    with pytest.raises(KeyError):
        cfg.set("cle_bidon", 1)


def test_set_sauve_et_recharge(tmp_path):
    path = str(tmp_path / "config.json")
    cfg = Config(path)
    cfg.set("host", "10.0.0.5")
    cfg.set("port", 2222)

    # Le fichier est écrit sur disque (format version 2 — voir brique 16 : les
    # clés « serveur » vivent dans le profil actif). Relecture via `lire_json`
    # car le fichier est protégé sur ce poste (brique 18).
    data = lire_json(path)
    assert data["version"] == 2
    assert data["profils"][0]["host"] == "10.0.0.5"
    assert data["profils"][0]["port"] == 2222

    # Une nouvelle instance recharge les valeurs persistées…
    cfg2 = Config(path)
    assert cfg2.get("host") == "10.0.0.5"
    assert cfg2.get("port") == 2222
    # …et les défauts non modifiés restent intacts.
    assert cfg2.get("user") == "root"


def test_cles_inconnues_du_fichier_ignorees(tmp_path):
    path = str(tmp_path / "config.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"host": "srv", "intrus": 42}, fh)
    cfg = Config(path)
    assert cfg.get("host") == "srv"
    with pytest.raises(KeyError):
        cfg.get("intrus")


def test_fichier_corrompu_retombe_sur_defauts(tmp_path):
    path = str(tmp_path / "config.json")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{ ceci n'est pas du JSON")
    cfg = Config(path)
    assert cfg.get("host") == ""
    assert cfg.get("port") == 22
