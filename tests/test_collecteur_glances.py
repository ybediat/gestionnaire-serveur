"""Tests du programme collecteur (`_SCRIPT_COLLECTE`) posé sur le serveur.

Le script tourne seul dans un conteneur `python:3-alpine` : on l'exécute ici
dans un espace de noms à part (sans sa boucle `__main__`), Glances remplacé
par des réponses en mémoire. Vérifie l'équilibre voulu le 08/12/2026 :
Glances 5 seul, mémoire + swap, débits moyens sur l'intervalle, filtres des
doublons, ajout ligne par ligne et compactage borné.
"""
import json
import signal
import subprocess
import sys
import time

import pytest

from parcours.docker_apps import _SCRIPT_COLLECTE


class _Reponse:
    def __init__(self, objet):
        self._texte = json.dumps(objet).encode()

    def read(self):
        return self._texte

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _glances(version: str, plugins: dict):
    """Faux `urlopen` : ne répond que sous `/api/<version>/`."""
    appels = []

    def urlopen(url, timeout=5):
        appels.append(url)
        prefixe = f"http://glances:61208/api/{version}/"
        if not url.startswith(prefixe):
            raise OSError("404")
        nom = url[len(prefixe):]
        if nom not in plugins:
            raise OSError("404")
        return _Reponse(plugins[nom])

    urlopen.appels = appels
    return urlopen


def _charger(tmp_path, urlopen, horloge):
    ns = {"__name__": "collecte"}
    exec(compile(_SCRIPT_COLLECTE, "collecte.py", "exec"), ns)
    ns["urllib"].request.urlopen = urlopen   # remplacé dans le module du script
    ns["DOSSIER"] = str(tmp_path)
    ns["POINTS"] = str(tmp_path / "historique.jsonl")
    ns["DERNIER"] = str(tmp_path / "dernier.json")
    ns["ANCIEN"] = str(tmp_path / "historique.json")
    ns["time"] = type("T", (), {"monotonic": staticmethod(lambda: horloge[0])})
    return ns


def _plugins_v5(recu_cumul: int, lu_cumul: int) -> dict:
    return {
        "load": {"min5": 1.0, "cpucore": 4},
        "mem": {"total": 8, "percent": 42.25},
        "memswap": {"total": 2, "percent": 3.0},
        "network": {"_key": "interface_name", "data": [
            {"interface_name": "eth0", "bytes_recv": 999, "bytes_recv_cumul": recu_cumul,
             "bytes_sent": 0, "bytes_sent_cumul": 0},
            {"interface_name": "docker0", "bytes_recv": 5, "bytes_recv_cumul": recu_cumul,
             "bytes_sent": 0, "bytes_sent_cumul": 0},
        ]},
        "diskio": {"_key": "disk_name", "data": [
            {"disk_name": "sda", "read_bytes": 1, "read_bytes_cumul": lu_cumul,
             "write_bytes": 0, "write_bytes_cumul": 0},
            {"disk_name": "dm-0", "read_bytes": 1, "read_bytes_cumul": lu_cumul,
             "write_bytes": 0, "write_bytes_cumul": 0},
        ]},
        # Glances 5 : enveloppe {"data": [...]} pour les plugins « collection ».
        "sensors": {"_key": "label", "data": [
            {"label": "Package id 0", "value": 51.0, "unit": "C", "type": "temperature_core"}]},
        "processlist/top/10": [
            {"name": "a", "cpu_percent": 1.0, "memory_percent": 2.0},
            {"name": "b", "cpu_percent": 9.0, "memory_percent": 1.0},
        ],
    }


@pytest.fixture
def horloge():
    return [100.0]


def test_glances_5_memoire_swap_et_debit_moyen(tmp_path, horloge):
    ns = _charger(tmp_path, _glances("5", _plugins_v5(0, 0)), horloge)
    premier, _ = ns["echantillon"]()
    assert premier["memoire_pct"] in (42.2, 42.3)   # arrondi au dixième
    assert premier["swap_pct"] == 3.0
    assert premier["charge_pct"] == 25.0
    # Premier tour : pas encore de compteur précédent → débit instantané de Glances.
    assert premier["reseau_rx_kbps"] == round(999 / 1024, 1)
    # 20 s plus tard, 20 Mo reçus et 2 Mo lus : moyenne exacte sur l'intervalle,
    # docker0 et dm-0 (doublons) ignorés.
    horloge[0] += 20
    ns["urllib"].request.urlopen = _glances("5", _plugins_v5(20 * 1024 * 1024, 2 * 1024 * 1024))
    second, dernier = ns["echantillon"]()
    assert second["reseau_rx_kbps"] == 1024.0
    assert second["disque_lecture_kbps"] == 102.4
    assert [p["nom"] for p in dernier["processus"]] == ["b", "a"]
    assert second["temperature_max"] == 51.0
    assert second["temperature_label"] == "Package id 0"


def test_sans_swap_pas_de_cle_et_seule_l_api_5_est_lue(tmp_path, horloge):
    plugins = _plugins_v5(0, 0)
    plugins["memswap"] = {"total": 0, "percent": 0.0}   # pas de swap → pas de clé
    faux = _glances("5", plugins)
    ns = _charger(tmp_path, faux, horloge)
    point, _ = ns["echantillon"]()
    assert "swap_pct" not in point
    assert faux.appels and all("/api/5/" in url for url in faux.appels)


def test_glances_4_n_est_plus_lu(tmp_path, horloge):
    ns = _charger(tmp_path, _glances("4", _plugins_v5(0, 0)), horloge)
    with pytest.raises(OSError):
        ns["echantillon"]()


def test_glances_injoignable_leve(tmp_path, horloge):
    """Le tour est abandonné (la boucle principale l'attrape), rien n'est écrit."""
    ns = _charger(tmp_path, _glances("5", {}), horloge)
    with pytest.raises(OSError):
        ns["echantillon"]()


def test_ajout_ligne_compactage_et_reprise_ancien_format(tmp_path, horloge):
    ns = _charger(tmp_path, _glances("5", _plugins_v5(0, 0)), horloge)
    # Ancien fichier d'un collecteur d'avant le 08/12/2026 : repris puis retiré.
    ancien = [{"horodatage": f"2026-12-07T10:00:{i:02d}", "charge_pct": 1.0} for i in range(5)]
    (tmp_path / "historique.json").write_text(json.dumps({"points": ancien, "dernier": {}}))
    ns["MAX_POINTS"] = 3
    ns["reprendre_ancien_format"]()
    assert not (tmp_path / "historique.json").exists()
    assert len(ns["lire_points"]()) == 3
    # Une ligne coupée (arrêt brutal) n'empêche pas de relire le reste.
    with open(tmp_path / "historique.jsonl", "a", encoding="utf-8") as f:
        f.write('{"horodatage": "coupé')
    ns["compacter"]()
    lignes = (tmp_path / "historique.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lignes) == 3
    assert all(json.loads(ligne)["horodatage"].startswith("2026-12-07") for ligne in lignes)


def test_ligne_compacte(tmp_path, horloge):
    ns = _charger(tmp_path, _glances("5", _plugins_v5(0, 0)), horloge)
    ligne = ns["ligne"]({"horodatage": "x", "a": 1.5})
    assert ligne == '{"horodatage":"x","a":1.5}\n'


# ------------------------------------------- arrêt propre sur `docker stop`
@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM : signal POSIX")
def test_sigterm_arrete_le_collecteur_avec_le_code_0(tmp_path):
    """`docker stop` envoie SIGTERM : le collecteur doit sortir aussitôt avec le
    code 0 (arrêt voulu), pas attendre d'être tué au bout de 10 s (code 137).
    Le vrai programme tourne dans un sous-processus, avec son dossier pointé
    sur tmp_path et Glances sur un port fermé (échecs rapides, ignorés)."""
    script = _SCRIPT_COLLECTE.replace(
        'DOSSIER = "/data"', f"DOSSIER = {str(tmp_path)!r}"
    ).replace(
        'BASE = "http://glances:61208/api/5"', 'BASE = "http://127.0.0.1:9/api/5"'
    )
    assert "127.0.0.1:9" in script and str(tmp_path) in script
    chemin = tmp_path / "collecte.py"
    chemin.write_text(script, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-I", str(chemin)])
    try:
        time.sleep(1.5)  # le temps d'entrer dans la boucle et son attente
        assert proc.poll() is None
        debut = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=5) == 0
        assert time.monotonic() - debut < 5
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
