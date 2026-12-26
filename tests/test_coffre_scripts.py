"""tests/test_coffre_scripts.py — Scripts générés du coffre hors-site.

Envoi de nuit (serveur principal) et nettoyage (second serveur) : syntaxe sh,
règles de sécurité (pas de secret, pas d'oubli de versions côté principal,
remise en service garantie), filtre jq des fausses versions comparé à
`coffre_restic.anomalies_versions`, lectures des résultats par l'appli.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import core.coffre_restic as cr
import core.coffre_scripts as cs

SH = shutil.which("sh")
JQ = shutil.which("jq")


# --------------------------------------------------------------------------- #
#                                  Exemples                                    #
# --------------------------------------------------------------------------- #
def _cible():
    return cr.CibleCoffre("192.168.1.20")


def _elements():
    return [
        cr.ElementCoffre("opencloud", "OpenCloud", "opencloud",
                         ("/var/lib/opencloud",), "arret"),
        cr.ElementCoffre("nextcloud", "Nextcloud", "nextcloud-app",
                         ("/var/www/html/data",), "maintenance_nextcloud",
                         (cr.BaseCoffre("postgres", "nextcloud-db", "nextcloud"),)),
        cr.ElementCoffre("bases", "Bases", "", (), "",
                         (cr.BaseCoffre("mariadb", "mariadb", "root",
                                        "MARIADB_ROOT_PASSWORD"),)),
    ]


def _envoi(**options):
    return cs.generer_script_envoi(_cible(), _elements(), **options)


def _nettoyage():
    return cs.generer_script_nettoyage("/srv/coffre", "principal", cr.Retention())


def _verifier_syntaxe(script: str):
    with tempfile.TemporaryDirectory() as dossier:
        chemin = Path(dossier) / "script.sh"
        chemin.write_text(script, encoding="utf-8", newline="\n")
        resultat = subprocess.run([SH, "-n", chemin.as_posix()],
                                  capture_output=True, text=True)
    assert resultat.returncode == 0, resultat.stderr


# --------------------------------------------------------------------------- #
#                               Script d'envoi                                 #
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("options", [{}, {"url_kuma": "https://kuma.exemple/api/push/abc",
                                          "limite_envoi_kio": 2000}])
def test_envoi_syntaxe_sh(options):
    _verifier_syntaxe(_envoi(**options))


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_envoi_sans_element_syntaxe_sh():
    _verifier_syntaxe(cs.generer_script_envoi(_cible(), []))


def test_envoi_n_oublie_jamais_de_version():
    script = _envoi()
    for mot in (" forget", " prune", "--remove-all", "rm -r", "system prune"):
        assert mot not in script


def test_envoi_relu_en_entier_par_la_garde():
    """Le script complet passe la garde (commentaires à apostrophes compris)…"""
    for options in ({}, {"url_kuma": "https://kuma.exemple/api/push/abc?status=up&msg=OK",
                         "limite_envoi_kio": 2000}):
        script = _envoi(**options)
        assert cs.verifier_script_principal(script) == script


@pytest.mark.parametrize("intrus", [
    "restic forget --keep-last 1",
    "restic prune",
    "rm -rf \"$COFFRE\"",
    "sh -c 'restic unlock --remove-all'",
])
def test_garde_du_script_refuse_un_intrus(intrus):
    """… et refuse une commande qui oublie ou efface, où qu'elle soit."""
    script = _envoi().replace('exit "$CODE"\n', intrus + '\nexit "$CODE"\n')
    with pytest.raises(ValueError):
        cs.verifier_script_principal(script)


def test_garde_ignore_les_commentaires():
    assert cs.verifier_script_principal("# l'envoi : forget prune\necho ok\n")


def test_envoi_ne_contient_aucun_secret():
    # Les identifiants sont lus dans des fichiers ; jamais écrits dans le script.
    script = _envoi()
    assert "RESTIC_PASSWORD=" not in script
    assert "RESTIC_REST_PASSWORD" not in script
    assert "RESTIC_PASSWORD_FILE" in script
    assert cr.FICHIER_ACCES in script


def test_envoi_verrou_en_tete():
    lignes = _envoi().split("\n")
    verrou = next(i for i, l in enumerate(lignes) if "flock -n 9" in l)
    premiere_commande = next(i for i, l in enumerate(lignes) if "docker" in l)
    assert verrou < premiere_commande
    # L'envoi attend que le coffre se libère ; sinon la nuit sautée est notée.
    bloc = "\n".join(lignes[verrou:premiere_commande])
    assert f"flock -w {cr.ATTENTE_ENVOI_S} 9" in bloc
    assert f'echo "{cr.CODE_DEJA_EN_COURS} $(date +%s)"' in bloc
    assert f"exit {cr.CODE_DEJA_EN_COURS}" in bloc


def test_envoi_remise_en_service_dans_le_trap():
    script = _envoi()
    assert "trap fin EXIT" in script
    fin = script.split("fin() {", 1)[1].split("\n}\n", 1)[0]
    assert "remettre_en_service" in fin
    assert "-O exit" in fin            # le tunnel est refermé
    assert 'exit "$CODE"' in fin       # une remise ratée change le code
    # Seul ce qui a été arrêté PAR le script est redémarré.
    assert 'PREPARE_1=1; log "OpenCloud : arrêté' in script
    assert "maintenance:mode --off" in script


def test_envoi_n_arrete_pas_un_element_sans_mode():
    script = _envoi()
    bloc = script.split("# --- 3. Bases", 1)[1]
    assert "docker stop" not in bloc
    assert "maintenance:mode" not in bloc


def test_envoi_lance_dossiers_et_bases():
    script = _envoi(limite_envoi_kio=2000)
    assert "--volumes-from opencloud:ro" in script
    assert "--stdin-from-command" in script
    assert "pg_dumpall" in script and "mariadb-dump" in script
    # Liste, deux dossiers, deux bases.
    assert script.count("--limit-upload 2000") == 5
    assert f"--host {cr.HOTE_VERSIONS}" in script


def test_envoi_kuma_facultatif():
    assert "curl" not in _envoi()
    avec = _envoi(url_kuma="https://kuma.exemple/api/push/abc")
    assert "status=up" in avec and "status=down" in avec


def test_envoi_marqueur_distinct_de_la_sauvegarde_actuelle():
    from modules import planificateur
    assert cs.MARQUEUR_CRON_ENVOI != planificateur.MARQUEUR
    assert planificateur.MARQUEUR not in cs.MARQUEUR_CRON_ENVOI


def test_sauvegarde_actuelle_ne_connait_pas_le_coffre():
    # Système indépendant : l'ancien script n'importe rien du coffre.
    racine = Path(__file__).resolve().parent.parent
    for fichier in ("modules/planificateur.py", "modules/backups.py",
                    "core/backup_distant.py"):
        texte = (racine / fichier).read_text(encoding="utf-8")
        assert "coffre_restic" not in texte and "coffre_scripts" not in texte


def test_chemins_et_ligne_cron_envoi():
    chemins = cs.chemins_envoi("/home/yan")
    assert chemins["script"] == "/home/yan/.coffre-hors-site/envoi-nuit.sh"
    ligne = cs.ligne_cron_envoi(chemins["script"], chemins["journal"], (4, 30))
    assert ligne.startswith("30 4 * * * /home/yan/.coffre-hors-site/envoi-nuit.sh >> ")
    assert ligne.endswith("2>&1")
    # Heure invalide : repli sur l'heure par défaut.
    assert cs.ligne_cron_envoi("/s", "/j", (99, 0)).startswith("30 4 ")


# --------------------------------------------------------------------------- #
#                         Script du second serveur                             #
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(SH is None, reason="sh absent")
def test_nettoyage_syntaxe_sh():
    _verifier_syntaxe(_nettoyage())


def test_nettoyage_suspendu_si_anomalies():
    script = _nettoyage()
    anomalies = script.index(f"etat {cs.CODE_ANOMALIES} anomalies")
    oubli = script.index(" forget ")
    assert anomalies < oubli
    assert "jq-absent" in script
    assert "--keep-within-daily 7d" in script
    assert "--group-by host,paths,tags" in script


def test_nettoyage_controle_le_dimanche():
    script = _nettoyage()
    assert 'date +%u)" = 7' in script
    assert "--read-data-subset=5%" in script


def test_cron_nettoyage():
    contenu = cs.contenu_cron_nettoyage("/srv/coffre", (11, 0))
    assert "0 11 * * * root /srv/coffre/nettoyage.sh >> /srv/coffre/nettoyage.log 2>&1" in contenu
    assert contenu.endswith("\n")       # cron.d ignore une dernière ligne sans saut


# --------------------------------------------------------------------------- #
#                 Filtre jq des fausses versions (vs Python)                   #
# --------------------------------------------------------------------------- #
MAINTENANT = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _version(heure: datetime, element="opencloud", chemins=("/var/lib/opencloud",),
             fuseau="Z"):
    if fuseau == "Z":
        texte = heure.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    else:
        texte = heure.astimezone(timezone(timedelta(hours=1))).strftime(
            "%Y-%m-%dT%H:%M:%S.123456789+01:00")
    return {"id": "a" * 64, "time": texte, "hostname": cr.HOTE_VERSIONS,
            "tags": [f"source:{element}"], "paths": list(chemins)}


def _jq(versions) -> list[str]:
    resultat = subprocess.run(
        [JQ, "-r", "--argjson", "maintenant", str(int(MAINTENANT.timestamp())),
         "--argjson", "seuil", str(cr.SEUIL_VERSIONS_PAR_JOUR),
         "--argjson", "tolerance", str(cr.TOLERANCE_FUTUR_S),
         cs.FILTRE_ANOMALIES_JQ],
        input=json.dumps(versions), capture_output=True, text=True)
    assert resultat.returncode == 0, resultat.stderr
    return [l for l in resultat.stdout.split("\n") if l]


def _python(versions) -> list[str]:
    return cr.anomalies_versions(cr.lire_versions(json.dumps(versions)), MAINTENANT)


CAS = {
    "normal": [_version(MAINTENANT - timedelta(days=j)) for j in range(10)],
    "futur": [_version(MAINTENANT + timedelta(days=30))],
    "futur-dans-la-tolerance": [_version(MAINTENANT + timedelta(minutes=30))],
    # Versions passées d'au moins une minute : jq ignore les fractions de
    # seconde, Python non (écart sans portée réelle, hors du test).
    "rafale": [_version(MAINTENANT - timedelta(minutes=10 * i + 1)) for i in range(8)],
    "rafale-fuseau-paris": [_version(MAINTENANT - timedelta(minutes=10 * i + 1), fuseau="+01")
                            for i in range(8)],
    "series-differentes": (
        [_version(MAINTENANT - timedelta(minutes=10 * i + 1)) for i in range(4)]
        + [_version(MAINTENANT - timedelta(minutes=10 * i + 1), chemins=("/autre",))
           for i in range(4)]),
    "date-illisible": [dict(_version(MAINTENANT), time="hier soir")] * 9,
}


@pytest.mark.skipif(JQ is None, reason="jq absent")
@pytest.mark.parametrize("nom", sorted(CAS))
def test_filtre_jq_meme_resultat_que_python(nom):
    versions = CAS[nom]
    # Les lignes du script, relues par l'appli, donnent les phrases de Python.
    assert cs.lire_anomalies_nettoyage("\n".join(_jq(versions))) == _python(versions)


@pytest.mark.skipif(JQ is None, reason="jq absent")
def test_filtre_jq_lignes_attendues():
    assert _jq(CAS["normal"]) == []
    assert _jq(CAS["futur"]) == ["futur 1"]
    assert _jq(CAS["rafale-fuseau-paris"]) == ["rafale opencloud 8"]


# --------------------------------------------------------------------------- #
#                          Lectures pour l'appli                               #
# --------------------------------------------------------------------------- #
def test_lire_etat_nettoyage():
    etat = cs.lire_etat_nettoyage("2 1766140000 anomalies\n")
    assert etat == cs.EtatNettoyage(2, 1766140000, "anomalies")
    texte, echec = cs.libelle_etat_nettoyage(etat)
    assert echec and "SUSPENDU" in texte and "/" in texte
    assert cs.lire_etat_nettoyage("") is None
    assert cs.lire_etat_nettoyage("x y z") is None
    texte, echec = cs.libelle_etat_nettoyage(None)
    assert not echec


def test_lire_anomalies_ignore_l_inconnu():
    messages = cs.lire_anomalies_nettoyage(
        "futur 2\nrafale opencloud 9\nrafale <script> 9\nn'importe quoi\n")
    assert len(messages) == 3
    assert "<script>" not in messages[2] and "sans élément" in messages[2]


def test_lire_rapport():
    texte = (
        '{"element":"opencloud","partie":"dossiers","code":0,"fin":1766140000,'
        '"resume":{"message_type":"summary","files_new":3,"data_added":1024,'
        '"total_duration":12.5,"snapshot_id":"' + "b" * 64 + '"}}\n'
        '{"element":"tunnel","partie":"ouverture","code":1,"fin":1766140001,"resume":null}\n'
        "pas du json\n"
    )
    lignes = cs.lire_rapport(texte)
    assert [(l.element, l.partie, l.code) for l in lignes] == [
        ("opencloud", "dossiers", 0), ("tunnel", "ouverture", 1)]
    assert lignes[0].resume is not None
    assert lignes[1].resume is None


# --------------------------------------------------------------------------- #
#        Script d'envoi exécuté pour de vrai, avec de faux ssh/docker/curl     #
# --------------------------------------------------------------------------- #
_RESUME = '{"message_type":"summary","files_new":1,"data_added":10,"snapshot_id":"' + "c" * 64 + '"}'


def _faux_outils(dossier: Path, *, ssh_code=0, run_code=0):
    """Faux `ssh`, `docker`, `curl` (et binaire restic) qui notent leurs appels."""
    bin_ = dossier / "faux"
    bin_.mkdir()
    appels = dossier / "appels.txt"
    outils = {
        "ssh": f'echo "ssh $*" >> {appels.as_posix()}\nexit {ssh_code}\n',
        "curl": f'echo "curl $*" >> {appels.as_posix()}\nexit 0\n',
        "docker": (
            f'echo "docker $*" >> {appels.as_posix()}\n'
            'case "$1" in\n'
            "  inspect) echo true ;;\n"
            f"  run) echo '{_RESUME}'; exit {run_code} ;;\n"
            "esac\n"
            "exit 0\n"
        ),
    }
    for nom, corps in outils.items():
        f = bin_ / nom
        f.write_text("#!/bin/sh\n" + corps, encoding="utf-8", newline="\n")
        f.chmod(0o755)
    home = dossier / "home"
    coffre = home / ".coffre-hors-site"
    (coffre / "bin").mkdir(parents=True)
    (coffre / "acces-depot").write_text("", encoding="utf-8")
    restic = coffre / "bin" / "restic"
    restic.write_text(f"#!/bin/sh\necho \"restic $*\" >> {appels.as_posix()}\necho '{_RESUME}'\n",
                      encoding="utf-8", newline="\n")
    restic.chmod(0o755)
    return bin_, home, appels


def _lancer_envoi(tmp_path, **options):
    import os
    bin_, home, appels = _faux_outils(tmp_path, **options)
    script = tmp_path / "envoi.sh"
    script.write_text(_envoi(url_kuma="https://kuma.exemple/api/push/abc"),
                      encoding="utf-8", newline="\n")
    env = dict(os.environ, HOME=str(home), PATH=f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}")
    res = subprocess.run([SH, str(script)], env=env, capture_output=True, text=True, timeout=60)
    coffre = home / ".coffre-hors-site"
    rapport = (coffre / cs.FICHIER_RAPPORT).read_text(encoding="utf-8") \
        if (coffre / cs.FICHIER_RAPPORT).exists() else ""
    return res, appels.read_text(encoding="utf-8"), rapport, coffre


_OUTILS_UNIX = SH is not None and shutil.which("flock") is not None


@pytest.mark.skipif(not _OUTILS_UNIX, reason="sh ou flock absent")
def test_envoi_reel_tout_va_bien(tmp_path):
    res, appels, rapport, coffre = _lancer_envoi(tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    lignes = cs.lire_rapport(rapport)
    assert [(l.element, l.partie, l.code) for l in lignes] == [
        (cr.ELEMENT_LISTE, "liste", 0),
        ("opencloud", "dossiers", 0),
        ("nextcloud", "dossiers", 0),
        ("nextcloud", "base-postgres-nextcloud-db", 0),
        ("bases", "base-mariadb-mariadb", 0),
    ]
    assert all(l.resume is not None for l in lignes)
    # Ce qui a été arrêté ou mis en maintenance est remis en service.
    assert f"docker stop -t {cs.ARRET_ENVOI_S} opencloud" in appels
    assert "docker start opencloud" in appels
    assert "maintenance:mode --on" in appels and "maintenance:mode --off" in appels
    assert "status=up" in appels
    assert (coffre / cr.FICHIER_ETAT).read_text().split()[0] == "0"
    assert "-O exit" in appels.splitlines()[-2] or any(
        "-O exit" in l for l in appels.splitlines()[-3:])


@pytest.mark.skipif(not _OUTILS_UNIX, reason="sh ou flock absent")
def test_envoi_reel_tunnel_ferme(tmp_path):
    res, appels, rapport, coffre = _lancer_envoi(tmp_path, ssh_code=255)
    assert res.returncode == 1
    assert [(l.element, l.partie) for l in cs.lire_rapport(rapport)] == [("tunnel", "ouverture")]
    assert "docker stop" not in appels and "status=down" in appels
    assert (coffre / cr.FICHIER_ETAT).read_text().split()[0] == "1"


@pytest.mark.skipif(not _OUTILS_UNIX, reason="sh ou flock absent")
def test_envoi_reel_echec_remet_quand_meme_en_service(tmp_path):
    res, appels, rapport, _coffre = _lancer_envoi(tmp_path, run_code=1)
    assert res.returncode == 1
    assert "docker start opencloud" in appels
    assert "maintenance:mode --off" in appels
    assert "status=down" in appels
    # Les bases (binaire restic) passent quand même : un échec n'arrête pas la nuit.
    codes = {(l.element, l.partie): l.code for l in cs.lire_rapport(rapport)}
    assert codes[("opencloud", "dossiers")] == 1
    assert codes[("bases", "base-mariadb-mariadb")] == 0


def test_envoi_lance_la_pile_si_l_element_en_a_une():
    elements = [cr.ElementCoffre("opencloud", "OpenCloud", "opencloud",
                                 ("/var/lib/opencloud",), "arret", pile="/opt/stacks/opencloud")]
    script = cs.generer_script_envoi(_cible(), elements)
    assert "opencloud/pile.tar.gz" in script
    assert "noter opencloud pile " in script
    # Sans pile, rien de nouveau dans le script.
    assert "pile.tar.gz" not in _envoi()


# --------------------------------------------------------------------------- #
#         Versions antidatées : date d'arrivée (relecture du 21/12/2026)        #
# --------------------------------------------------------------------------- #
import os  # noqa: E402
import shlex  # noqa: E402


def _arrivee(version: dict, arrivee: datetime, ident: str) -> dict:
    return dict(version, id=ident, arrivee=int(arrivee.timestamp()))


CAS_ARRIVEES = {
    "nuits-normales": [
        _arrivee(_version(MAINTENANT - timedelta(days=j, hours=7)),
                 MAINTENANT - timedelta(days=j, hours=6), f"v{j}") for j in range(1, 8)],
    "fausses-de-23h59": (
        [_arrivee(_version(MAINTENANT - timedelta(days=j, hours=7)),
                  MAINTENANT - timedelta(days=j, hours=6), f"v{j}") for j in range(1, 8)]
        + [_arrivee(_version(MAINTENANT - timedelta(days=j, minutes=-719)),
                    MAINTENANT - timedelta(minutes=5), f"f{j}") for j in range(2, 8)]),
    "depot-recopie": [
        _arrivee(_version(MAINTENANT - timedelta(days=j, hours=7)),
                 MAINTENANT - timedelta(hours=2), f"c{j}") for j in range(1, 8)],
}


@pytest.mark.skipif(JQ is None, reason="jq absent")
@pytest.mark.parametrize("nom", sorted(CAS_ARRIVEES))
def test_filtre_jq_antidatees_comme_python(nom):
    versions = CAS_ARRIVEES[nom]
    assert cs.lire_anomalies_nettoyage("\n".join(_jq(versions))) == _python(versions)


@pytest.mark.skipif(JQ is None, reason="jq absent")
def test_filtre_jq_antidatees_lignes():
    assert _jq(CAS_ARRIVEES["nuits-normales"]) == []
    assert _jq(CAS_ARRIVEES["depot-recopie"]) == []
    assert _jq(CAS_ARRIVEES["fausses-de-23h59"]) == ["antidatee 6"]


@pytest.mark.skipif(JQ is None or SH is None, reason="jq ou sh absent")
def test_commande_versions_datees_ajoute_l_arrivee(tmp_path):
    instantanes = tmp_path / "donnees" / "principal" / "snapshots"
    instantanes.mkdir(parents=True)
    (instantanes / ("a" * 64)).write_text("x")
    os.utime(instantanes / ("a" * 64), (1766205000, 1766205000))
    versions = [{"id": "a" * 64, "time": "2026-12-20T04:30:00Z"},
                {"id": "b" * 64, "time": "2026-12-20T04:30:00Z"}]
    snapshots = f"echo {shlex.quote(json.dumps(versions))}"
    commande = cs.commande_versions_datees(snapshots, "DOSSIER", "principal")
    resultat = subprocess.run([SH, "-c", commande], capture_output=True, text=True,
                              env={**os.environ, "DOSSIER": tmp_path.as_posix()})
    assert resultat.returncode == 0, resultat.stderr
    lues = cr.lire_versions(resultat.stdout)
    assert {v.id[0]: v.arrivee for v in lues} == {"a": 1766205000, "b": None}


def test_nettoyage_lit_les_dates_d_arrivee():
    script = cs.generer_script_nettoyage("/srv/coffre", "principal", cr.Retention())
    assert "donnees/principal/snapshots" in script and "versions.brut.tmp" in script
    assert cs.lire_anomalies_nettoyage("antidatee 3") and "antidatée" in cs.lire_anomalies_nettoyage("antidatee 3")[0]


def test_envoi_arrete_avec_delai_et_verrou_commun():
    element = cr.element_depuis_dict({"id": "opencloud", "libelle": "OpenCloud",
                                      "conteneur": "opencloud", "chemins": ["/var/lib/opencloud"],
                                      "mode": "arret"})
    script = cs.generer_script_envoi(_cible(), [element])
    assert f"docker stop -t {cs.ARRET_ENVOI_S} opencloud" in script
    assert cs.VERROU_APPLICATIONS_REL in script
    assert f"flock -w {cs.ATTENTE_APPLICATIONS_S} 8" in script
    if SH is not None:
        assert subprocess.run([SH, "-n", "-c", script]).returncode == 0


def test_envoi_retire_une_marque_perimee():
    """Relecture bêta M7 : l'application a redémarré depuis une restauration
    inachevée, sa marque part et l'envoi reprend."""
    script = _envoi()
    assert "marque_perimee() {" in script
    assert ('marque_perimee "$COFFRE/sur-place-inacheve-opencloud" opencloud; then'
            in script)
    # Sans conteneur principal (bases seules) : pas de test de démarrage.
    assert "marque_perimee \"$COFFRE/sur-place-inacheve-bases\"" not in script
