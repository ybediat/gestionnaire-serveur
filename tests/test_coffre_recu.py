"""Tests de core/coffre_recu.py : page « Coffre reçu » du second serveur
(lecture de l'état, phrases, gestes) et réponses factices."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import coffre_cle as cc
from core import coffre_recu as rc
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core.fake_fixtures import FIXTURES, FIXTURES_DIR, load_fixture_body

SH = shutil.which("sh")
D = "/mnt/sauvegardes/coffre-hors-site"


def _fixture(nom: str) -> str:
    with open(os.path.join(FIXTURES_DIR, nom), encoding="utf-8") as fh:
        return fh.read()


def _script(cmd: str) -> str:
    """Le script passé à `sudo sh -c '…'`."""
    mots = shlex.split(cmd)
    assert mots[:3] == ["sudo", "sh", "-c"]
    return mots[3]


# ------------------------------------------------------------------ lecture
def test_page_visible_sans_sudo():
    assert rc.build_present_cmd() == "[ -f /etc/cron.d/gestionnaire-serveur-coffre ]"
    from modules.coffre_recu import get_page

    page = get_page()
    assert page.page_id == "coffre_recu" and page.visible_si == rc.build_present_cmd()


def test_lecture_sans_secret():
    script = rc.script_lire()
    assert "mdp-depot" not in script and ".htpasswd" not in script
    assert rc.build_lire_cmd().startswith("sudo sh -c ")


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_lecture_reelle_retrouve_le_dossier_dans_le_cron():
    """Le dossier et l'horaire sont relus dans la vraie ligne de cron écrite
    par le parcours ; les fichiers du nettoyage sont lus dans ce dossier."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        (dossier / "donnees").mkdir(parents=True)
        (dossier / cs.FICHIER_ETAT_NETTOYAGE).write_text("2 1797678000 anomalies\n")
        (dossier / cs.FICHIER_ANOMALIES).write_text("futur 2\n")
        (dossier / cs.FICHIER_CONTROLE).write_text("1797591600\n")
        cron = Path(racine) / "cron"
        cron.write_text(cs.contenu_cron_nettoyage(dossier.as_posix(), (11, 30)))
        script = rc.script_lire().replace(cs.FICHIER_CRON_NETTOYAGE, cron.as_posix())
        sortie = subprocess.run([SH, "-c", script], capture_output=True, text=True).stdout
    etat = rc.lire(sortie)
    assert etat.dossier == dossier.as_posix()
    assert etat.horaire == (11, 30)
    assert etat.nettoyage == cs.EtatNettoyage(2, 1797678000, "anomalies")
    assert len(etat.anomalies) == 1 and "futur" in etat.anomalies[0]
    assert etat.dernier_controle == 1797591600
    assert etat.octets_occupes is not None and etat.octets_libres is not None


def test_place_lue_par_etiquette():
    """`du` muet : la place libre ne passe jamais pour la place occupée."""
    etat = rc.lire("@@@COFFRE-RECU place\noccupe \nlibre 412316860416\n")
    assert etat.octets_occupes is None and etat.octets_libres == 412316860416
    assert "occupés" not in rc.phrase_place(etat)


def test_lire_fixture():
    etat = rc.lire(_fixture("coffre_recu.txt"))
    assert etat.dossier == D and etat.horaire == (11, 0)
    assert etat.recepteur == "running" and len(etat.cles) == 1
    assert etat.nettoyage.etape == "termine" and etat.anomalies == []
    assert etat.octets_occupes == 13421772800 and etat.octets_libres == 412316860416
    assert len(etat.versions) == 5 and etat.cle_coupee == ""


def test_lire_dossier_refuse():
    etat = rc.lire("@@@COFFRE-RECU dossier\n/tmp/x y;rm\n@@@COFFRE-RECU recepteur\n\nexited\n")
    assert etat.dossier == "" and etat.recepteur == "exited"


# ------------------------------------------------------------------ phrases
def test_phrases():
    etat = rc.lire(_fixture("coffre_recu.txt"))
    assert rc.phrase_recepteur(etat)[1] == "reussite"
    assert "12,5 Go occupés" in rc.phrase_place(etat)
    assert rc.phrase_derniere_version(etat).startswith("5 version(s)")
    assert rc.phrase_cle(etat)[1] == "reussite"
    etat.recepteur = "exited"
    assert "pause" in rc.phrase_recepteur(etat)[0]
    etat.recepteur = "absent"
    assert rc.phrase_recepteur(etat)[1] == "probleme"
    etat.recepteur = "restarting"
    phrase, niveau = rc.phrase_recepteur(etat)
    assert "boucle" in phrase and niveau == "probleme"


def test_derniere_version_ignore_les_versions_futures():
    etat = rc.lire(_fixture("coffre_recu.txt"))
    fausse = cr.Version("f" * 64, "ffffffff", datetime(2030, 1, 1, tzinfo=timezone.utc),
                        "opencloud", ("/var/lib/opencloud",), "h")
    etat.versions = [fausse, *etat.versions]
    phrase = rc.phrase_derniere_version(etat)
    assert "2030" not in phrase and "19/12/2026" in phrase


def test_nettoyage_suspendu_puis_versions_ecartees():
    etat = rc.lire(_fixture("coffre_recu.txt"))
    etat.nettoyage = cs.EtatNettoyage(2, 1797678000, "anomalies")
    etat.anomalies = ["1 version(s) datée(s) dans le futur"]
    assert rc.phrase_nettoyage(etat)[1] == "probleme"
    etat.anomalies = []          # écartées depuis la page, liste réécrite
    phrase, niveau = rc.phrase_nettoyage(etat)
    assert niveau == "info" and "relancez" in phrase
    etat.nettoyage = cs.EtatNettoyage(0, 1797678000, "termine")
    assert rc.phrase_nettoyage(etat)[1] == "reussite"


def test_phrase_cle_coupee_et_deux_cles():
    etat = rc.lire(_fixture("coffre_recu.txt"))
    garde = cc.blob_cle(_fixture("coffre_cle_autorisees.txt"))
    etat.cles, etat.cle_coupee = [], f"ssh-ed25519 {garde}"
    phrase, niveau = rc.phrase_cle(etat)
    assert niveau == "probleme" and "SHA256:" in phrase
    etat.cles = [garde, cc.blob_cle(_fixture("coffre_cle_neuve.txt"))]
    assert rc.phrase_cle(etat)[1] == "info"


def test_versions_futures():
    maintenant = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    normale = cr.Version("a" * 64, "aaaaaaaa", maintenant - timedelta(hours=8), "x", ("/d",), "h")
    proche = cr.Version("b" * 64, "bbbbbbbb", maintenant + timedelta(minutes=30), "x", ("/d",), "h")
    future = cr.Version("c" * 64, "cccccccc", maintenant + timedelta(days=400), "x", ("/d",), "h")
    assert rc.versions_futures([normale, proche, future], maintenant) == [future]
    sans_fuseau = cr.Version("d" * 64, "dddddddd", datetime(2030, 1, 1), "x", ("/d",), "h")
    assert rc.versions_futures([sans_fuseau], maintenant) == []
    assert rc.versions_futures([future], datetime(2026, 12, 20, 12, 0)) == [future]


# ------------------------------------------------------------------- gestes
def test_ecarter_seulement_des_identifiants_valides_sans_prune():
    script = _script(rc.build_ecarter_cmd(D, ["04A1B2C3", "f" * 64]))
    assert f" forget 04a1b2c3 {'f' * 64} || exit $?" in script
    assert "--prune" not in script and "prune" not in script.split()
    # Sous le verrou du nettoyage, dans un conteneur qui n'est pas le sien.
    assert 'flock -n 9 || exit 75' in script
    assert "--name gs-coffre-restic-page " in script and "-nettoyage " not in script
    for mauvais in ([], ["latest"], ["04a1b2c3; rm"], ["abc"]):
        with pytest.raises(ValueError):
            rc.build_ecarter_cmd(D, mauvais)


def test_lire_versions_lecture_seule():
    script = _script(rc.build_lire_versions_cmd(D))
    assert "--json snapshots" in script and script.endswith("fi") and "forget" not in script
    # Avec les dates d'arrivée (versions antidatées) quand jq est là.
    assert "donnees/principal/snapshots" in script
    assert 'flock -n 9 || exit 75' in script and "gs-coffre-restic-page" in script
    assert "nettoyage tourne" in rc.message_geste_versions(rc.CODE_VERROU_PRIS)


def test_conteneur_du_nettoyage_inchange():
    """Le script de nuit garde son nom de conteneur ; un rôle inventé est refusé."""
    assert "--name gs-coffre-restic-nettoyage " in cr.build_controle_cmd(D, "principal")
    with pytest.raises(ValueError):
        cr.commande_restic_second(["snapshots"], D, "principal", role="x; rm")


def _faux_docker(dossier: Path, versions_json: str) -> Path:
    """`docker` factice : `forget` réussit, `snapshots` rend la liste donnée."""
    bin_dir = dossier / "bin"
    bin_dir.mkdir()
    (dossier / "versions-apres.json").write_text(versions_json)
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *snapshots*) cat {shlex.quote((dossier / "versions-apres.json").as_posix())} ;;\n'
        '  *forget*) echo forget >> "$(dirname "$0")/appels" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    return bin_dir


@pytest.mark.skipif(SH is None or shutil.which("flock") is None, reason="sh ou flock absent")
def test_ecarter_reecrit_la_liste_et_respecte_le_verrou():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        # Fichiers du dépôt : leur date dit l'arrivée de chaque version.
        (dossier / "donnees" / "principal" / "snapshots").mkdir(parents=True)
        (dossier / "versions.json").write_text('[{"id": "ancienne-liste"}]')
        (dossier / cs.FICHIER_ANOMALIES).write_text("futur 1\n")
        bin_dir = _faux_docker(Path(racine), "[]\n")
        env = dict(os.environ, PATH=f"{bin_dir.as_posix()}:{os.environ.get('PATH', '')}")
        script = _script(rc.build_ecarter_cmd(dossier.as_posix(), ["04a1b2c3"]))
        assert subprocess.run([SH, "-c", script], env=env).returncode == 0
        if shutil.which("jq"):
            assert (dossier / "versions.json").read_text() == "[]\n"
            assert (dossier / cs.FICHIER_ANOMALIES).read_text() == ""
        # Le nettoyage tient son verrou : rien n'est lancé, code 75.
        appels_avant = (bin_dir / "appels").read_text()
        tient = subprocess.Popen(["flock", "-n", (dossier / "nettoyage.lock").as_posix(),
                                  "sleep", "5"])
        try:
            time.sleep(0.3)
            code = subprocess.run([SH, "-c", script], env=env).returncode
        finally:
            tient.kill()
            tient.wait()
        assert code == rc.CODE_VERROU_PRIS
        assert (bin_dir / "appels").read_text() == appels_avant


def test_relancer_nettoyage_et_messages():
    script = _script(rc.build_relancer_nettoyage_cmd(D))
    assert script == f"{D}/nettoyage.sh >> {D}/nettoyage.log 2>&1"
    assert rc.message_nettoyage(0)[1] == "reussite"
    assert "suspendu" in rc.message_nettoyage(cs.CODE_ANOMALIES)[0]
    assert rc.message_nettoyage(75)[1] == "info"
    # Délai de l'appli dépassé : le nettoyage continue, ce n'est pas un échec.
    message, niveau = rc.message_nettoyage(-1)
    assert niveau == "info" and "continue" in message
    with pytest.raises(ValueError):
        rc.build_relancer_nettoyage_cmd("/")


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_couper_garde_la_cle_et_ne_l_ecrase_jamais():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        autorisees = Path(racine) / "authorized_keys"
        autorisees.write_text("ligne-de-la-cle\n")
        script = _script(rc.build_couper_cmd(dossier.as_posix())).replace(
            cc.FICHIER_AUTORISEES, autorisees.as_posix())
        assert subprocess.run([SH, "-c", script]).returncode == 0
        assert autorisees.read_text() == ""
        assert (dossier / rc.FICHIER_CLE_COUPEE).read_text() == "ligne-de-la-cle\n"
        # Deuxième coupure : fichier déjà vide, la clé gardée reste.
        assert subprocess.run([SH, "-c", script]).returncode == 0
        assert (dossier / rc.FICHIER_CLE_COUPEE).read_text() == "ligne-de-la-cle\n"


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_retablir_refuse_si_une_cle_est_deja_la():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        autorisees = Path(racine) / "authorized_keys"
        script = _script(rc.build_retablir_cmd(dossier.as_posix())).replace(
            cc.FICHIER_AUTORISEES, autorisees.as_posix())
        assert subprocess.run([SH, "-c", script], capture_output=True).returncode == 3
        (dossier / rc.FICHIER_CLE_COUPEE).write_text("ancienne\n")
        autorisees.write_text("cle-posee-depuis-le-principal\n")
        assert subprocess.run([SH, "-c", script], capture_output=True).returncode == 4
        assert autorisees.read_text() == "cle-posee-depuis-le-principal\n"
    assert rc.message_retablir(4)[1] == "info"


def test_pause_reprise():
    assert rc.build_pause_cmd() == "sudo docker stop gs-coffre-rest-server"
    assert rc.build_reprise_cmd() == "sudo docker start gs-coffre-rest-server"


# --------------------------------------------------------------- simulation
def test_reponses_factices():
    def reponse(cmd):
        cmd = re.sub(r"^sudo ", "sudo -S -p '' ", cmd)
        for motif, spec, code in FIXTURES:
            if re.search(motif, cmd):
                return load_fixture_body(spec), code
        return None

    assert reponse(rc.build_present_cmd()) == ("", 0)
    assert reponse(rc.build_lire_cmd()) == (_fixture("coffre_recu.txt"), 0)
    corps, code = reponse(rc.build_lire_versions_cmd(D))
    assert code == 0 and len(cr.lire_versions(corps)) == 6
    for cmd in (rc.build_ecarter_cmd(D, ["04a1b2c3"]), rc.build_relancer_nettoyage_cmd(D),
                rc.build_couper_cmd(D), rc.build_retablir_cmd(D),
                rc.build_pause_cmd(), rc.build_reprise_cmd()):
        assert reponse(cmd) == ("", 0), cmd


def test_avertissement_nom_du_dossier():
    from core import coffre_installation as ci

    assert ci.avertissement_nom_dossier(D) == ""
    assert ci.avertissement_nom_dossier(ci.DOSSIER_SECOND_DEFAUT) == ""
    assert "coffre-hors-site" in ci.avertissement_nom_dossier("/mnt/sauvegardes/coffre")


# ------------------------------------- supprimer les versions d'une application
def _version(ident, element):
    return cr.Version(ident * 8, ident * 8, datetime(2026, 12, 20, tzinfo=timezone.utc), element,
                      ("/d",), "h")


def test_seules_les_applications_plus_envoyees_sont_supprimables():
    versions = [_version("a", "essai"), _version("b", "garde"), _version("c", cr.ELEMENT_LISTE),
                _version("d", ""), _version("e", "essai")]
    groupes = rc.applications_supprimables(versions, {"garde"})
    assert {k: [v.id[0] for v in l] for k, l in groupes.items()} == {"essai": ["a", "e"]}


def test_liste_des_applications_illisible_ne_permet_rien():
    marque = rc._MARQUE_LISTE
    assert rc.lire_applications(f'[]\n{marque}\n{{"elements": [{{"id": "a"}}]}}')[1] == {"a"}
    for douteux in ("[]", f"[]\n{marque}\n", f"[]\n{marque}\nbruit", f"[]\n{marque}\n{{}}",
                    f'[]\n{marque}\n{{"elements": [{{}}]}}', f'[]\n{marque}\n{{"elements": null}}'):
        assert rc.lire_applications(douteux)[1] is None


def test_supprimer_application_commande_bornee():
    script = _script(rc.build_supprimer_application_cmd(D, "essai", ["04A1B2C3"]))
    assert " forget 04a1b2c3 " in script and "--prune" not in script and "--keep" not in script
    assert script.index("jq -e --arg id essai") < script.index(" forget ")
    for mauvais in ("", "a;b", "A", cr.ELEMENT_LISTE):
        with pytest.raises(ValueError):
            rc.build_supprimer_application_cmd(D, mauvais, ["04a1b2c3"])
    for ids in ([], ["latest"], ["--prune"]):
        with pytest.raises(ValueError):
            rc.build_supprimer_application_cmd(D, "essai", ids)


@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("liste, code_jq, attendu", [
    ('{"elements": []}', "0 0", 0),
    ('{"elements": []}', "0 1", rc.CODE_ENCORE_ENVOYEE),
    ("bruit", "1 1", rc.CODE_LISTE_ILLISIBLE),
    (None, "0 0", rc.CODE_LISTE_ILLISIBLE),
])
def test_supprimer_application_relit_la_liste_avant(tmp_path, liste, code_jq, attendu):
    """Vrai script, faux docker/flock/jq : l'oubli ne part que si les deux
    contrôles passent (forme de la liste, puis application absente)."""
    outils = tmp_path / "bin"
    outils.mkdir()
    (tmp_path / "liste").write_text(liste or "", encoding="utf-8")
    forme, absente = code_jq.split()
    for nom, corps in {
        "flock": "exit 0",
        "jq": f'cat > /dev/null; case "$*" in *type*) exit {forme};; *--arg\\ id*) exit {absente};; esac',
        "docker": 'case "$*" in *forget*) echo oui > oublie;; *dump*) '
                  + ("cat liste" if liste is not None else "exit 1") + ";; *) echo '[]';; esac",
    }.items():
        (outils / nom).write_text(f"#!/bin/sh\n{corps}\n", encoding="utf-8", newline="\n")
        (outils / nom).chmod(0o755)
    script = _script(rc.build_supprimer_application_cmd("/coffre", "essai", ["04a1b2c3"]))
    script = script.replace("D=/coffre\n", "D=.\n")
    env = dict(os.environ, PATH=f"{outils}{os.pathsep}{os.environ.get('PATH', '')}")
    res = subprocess.run([SH, "-c", script], cwd=tmp_path, env=env, capture_output=True)
    assert res.returncode == attendu, res.stderr
    assert (tmp_path / "oublie").exists() == (attendu == 0)


def test_supprimer_application_en_simulation():
    def reponse(cmd):
        cmd = re.sub(r"^sudo ", "sudo -S -p '' ", cmd)
        for motif, spec, code in FIXTURES:
            if re.search(motif, cmd):
                return load_fixture_body(spec), code
        return None

    corps, code = reponse(rc.build_lire_applications_cmd(D))
    versions, envoyes = rc.lire_applications(corps)
    assert code == 0 and list(rc.applications_supprimables(versions, envoyes)) == ["nextcloud"]
    assert reponse(rc.build_supprimer_application_cmd(D, "nextcloud", ["04a1b2c3"])) == ("", 0)


def test_horloge_qui_recule_reconnue_avant_d_ecarter():
    """Contre-relecture du lot 1 (M5) : même retard pour toutes = horloge du
    principal, à vérifier avant d'écarter ; fausses versions déposées d'un
    coup = décalages très différents, pas d'alerte « horloge »."""
    from datetime import datetime, timedelta, timezone
    from core import coffre_recu as rc_
    from core import coffre_restic as cr_
    tz = timezone(timedelta(hours=1))
    debut = datetime(2026, 12, 10, 4, 30, tzinfo=tz)

    def version(n, date, arrivee):
        return cr_.Version(id=f"{n:064x}", court=f"{n:08x}", date=date,
                           element_id="nextcloud", chemins=("/x",), hote="a",
                           arrivee=int(arrivee.timestamp()))
    # Horloge reculée de 3 jours : chaque nuit annonce J-3.
    horloge = [version(i, debut + timedelta(days=i - 3), debut + timedelta(days=i, hours=1))
               for i in range(3)]
    assert rc_.decalage_horloge_probable(horloge) is not None
    assert "HORLOGE" in rc_.texte_ecarter(horloge)
    # Attaque : une fausse version par jour passé, toutes arrivées maintenant.
    maintenant = debut + timedelta(days=40)
    fausses = [version(100 + i, debut + timedelta(days=i, hours=19), maintenant)
               for i in range(5)]
    assert rc_.decalage_horloge_probable(fausses) is None
    assert "HORLOGE" not in rc_.texte_ecarter(fausses)
    assert "annoncée le" in rc_.texte_ecarter(fausses)
