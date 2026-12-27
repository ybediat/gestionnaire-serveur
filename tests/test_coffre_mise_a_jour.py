"""Tests de core/coffre_mise_a_jour.py : versions des programmes du coffre
hors-site (rest-server, restic), mise à jour, retour en arrière, réponses
factices. Les scripts sont aussi exécutés pour de vrai quand `sh` est là,
avec des `docker`, `flock`, `pgrep`, `realpath` et `sleep` factices."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from core import coffre_etat as ce
from core import coffre_installation as ci
from core import coffre_mise_a_jour as mj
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
    """Le script passé à `[sudo] sh -c '…'`."""
    mots = shlex.split(cmd)
    if mots[0] == "sudo":
        mots = mots[1:]
    assert mots[:2] == ["sh", "-c"] and len(mots) == 3
    return mots[2]


def _reponse_factice(commande: str):
    for motif, corps, code in FIXTURES:
        if re.search(motif, commande):
            return load_fixture_body(corps), code
    return None


# ------------------------------------------------------------------ versions
def test_etiquettes_et_versions():
    assert mj.etiquette("restic/rest-server:0.15.0") == "0.15.0"
    assert mj.etiquette("restic/rest-server:latest") == ""
    assert mj.version_image("restic/rest-server:0.14.0", mj.DEPOT_REST_SERVER) == "0.14.0"
    assert mj.version_image("autre/rest-server:0.14.0", mj.DEPOT_REST_SERVER) == ""
    assert mj.version_programme("restic 0.20.0 compiled with go1.24.5 on linux/amd64\n") == "0.20.0"
    assert mj.version_programme("bash: restic: not found") == ""
    assert mj.VERSION_REST_SERVER == mj.etiquette(cr.IMAGE_REST_SERVER) != ""


@pytest.mark.parametrize("en_place, validee, attendu", [
    ("0.15.0", "0.15.0", "a_jour"),
    ("0.15", "0.15.0", "a_jour"),
    ("0.14.0", "0.15.0", "a_mettre_a_jour"),
    ("0.9.9", "0.15.0", "a_mettre_a_jour"),
    ("0.16.0", "0.15.0", "plus_recente"),
    ("", "0.15.0", "inconnue"),
])
def test_comparer(en_place, validee, attendu):
    assert mj.comparer(en_place, validee) == attendu


def test_version_validee_du_recepteur_a_sa_note():
    """À chaque changement de `IMAGE_REST_SERVER`, la note de ce qui change
    doit être écrite : la carte la montre avant de proposer la mise à jour."""
    assert mj.note_version("rest-server", mj.VERSION_REST_SERVER)


# ------------------------------------------------------- second : lecture
def test_lecture_second_dans_la_fixture():
    etat = rc.lire(_fixture("coffre_recu.txt"))
    v = etat.programmes
    assert v == mj.VersionsSecond(recepteur="0.14.0", protections=True, nettoyage=cr.VERSION_RESTIC)
    assert mj.recepteur_a_mettre_a_jour(v)
    assert not mj.nettoyage_a_mettre_a_jour(v)
    assert not mj.retour_recepteur_possible(v) and not mj.retour_nettoyage_possible(v)
    assert mj.phrase_recepteur(v, True)[1] == "probleme"
    assert mj.phrase_nettoyage(v)[1] == "reussite"


def test_lecture_second_sans_secret():
    lignes = "\n".join(mj.lignes_lecture_second("@@@X"))
    assert ".htpasswd" not in lignes and "mdp-depot" not in lignes
    # Seule la variable OPTIONS sort de l'environnement du conteneur.
    assert "grep '^OPTIONS='" in lignes
    assert all(ligne in rc.script_lire() for ligne in mj.lignes_lecture_second("@@@COFFRE-RECU"))


def test_jamais_redescendre_ni_proposer_sans_raison():
    plus_recent = mj.VersionsSecond(recepteur="9.0.0", protections=True, nettoyage="9.0.0")
    assert not mj.recepteur_a_mettre_a_jour(plus_recent)
    assert not mj.nettoyage_a_mettre_a_jour(plus_recent)
    assert "ne revenez pas" in mj.phrase_recepteur(plus_recent, True)[0]
    a_jour = mj.VersionsSecond(recepteur=mj.VERSION_REST_SERVER, protections=True,
                               nettoyage=cr.VERSION_RESTIC)
    assert not mj.recepteur_a_mettre_a_jour(a_jour)


def test_protections_absentes_alerte_et_propose_de_reecrire():
    v = mj.VersionsSecond(recepteur=mj.VERSION_REST_SERVER, protections=False)
    texte, niveau = mj.phrase_recepteur(v, True)
    assert niveau == "probleme" and "DANGER" in texte
    assert mj.recepteur_a_mettre_a_jour(v)


def test_nettoyage_qui_melange_les_versions():
    sections = {"image-nettoyage": "restic/restic:0.19.0\nrestic/restic:0.20.0"}
    v = mj.lire_versions_second(sections)
    assert v.nettoyage_melange and v.nettoyage == ""
    assert mj.nettoyage_a_mettre_a_jour(v)


def test_retour_proposé_seulement_vers_une_autre_version():
    v = mj.VersionsSecond(recepteur="0.15.0", protections=True, precedent_recepteur="0.14.0",
                          nettoyage="0.20.0", precedent_nettoyage="0.20.0")
    assert mj.retour_recepteur_possible(v)
    assert not mj.retour_nettoyage_possible(v)


# ---------------------------------------------------- principal : lecture
def test_lecture_principal_dans_la_fixture():
    etat = ce.lire_etat(_fixture("coffre_etat.txt"))
    assert etat.restic == mj.VersionsPrincipal(binaire=cr.VERSION_RESTIC, envoi=cr.VERSION_RESTIC)
    assert not mj.principal_a_mettre_a_jour(etat.restic)
    assert mj.phrase_principal(etat.restic)[1] == "reussite"
    # La lecture rend toujours 0 (dernière commande : `sort -u`).
    assert ce.build_lire_etat_cmd().rstrip().endswith("| sort -u")


def test_principal_ancien_binaire_ou_script_en_retard():
    ancien = mj.VersionsPrincipal(binaire="0.19.0", envoi="0.19.0")
    assert mj.principal_a_mettre_a_jour(ancien)
    script_en_retard = mj.VersionsPrincipal(binaire=cr.VERSION_RESTIC, envoi="0.19.0")
    assert mj.principal_a_mettre_a_jour(script_en_retard)
    assert "terminez" in mj.phrase_principal(script_en_retard)[0]
    # Envoi pas encore installé : seul le binaire compte.
    assert not mj.principal_a_mettre_a_jour(
        mj.VersionsPrincipal(binaire=cr.VERSION_RESTIC), envoi_installe=False)
    assert not mj.principal_a_mettre_a_jour(mj.VersionsPrincipal(binaire="99.0.0", envoi="0.1.0"))
    illisible = mj.phrase_principal(mj.VersionsPrincipal())
    assert illisible[1] == "probleme" and "Installer restic" in illisible[0]


# -------------------------------------------------------------- recherche
def test_phrases_de_recherche():
    texte, niveau = mj.phrase_recherche("rest-server", "0.16.0", "0.15.0", mj.URL_NOTES_REST_SERVER)
    assert niveau == "probleme" and "0.16.0" in texte and mj.URL_NOTES_REST_SERVER in texte
    assert mj.phrase_recherche("rest-server", "0.15.0", "0.15.0", "u")[1] == "reussite"
    assert mj.phrase_recherche("rest-server", "", "0.15.0", "u")[1] == "info"
    with pytest.raises(ValueError):
        mj.build_digest_latest_cmd("autre/image")
    assert "restic/rest-server:latest" in mj.build_digest_latest_cmd(mj.DEPOT_REST_SERVER)


# --------------------------------------------------------------- commandes
def test_commandes_du_second_serveur_bornees():
    for cmd in (mj.build_maj_recepteur_cmd(D), mj.build_retour_recepteur_cmd(D),
                mj.build_maj_nettoyage_cmd(D), mj.build_retour_nettoyage_cmd(D)):
        assert cmd.startswith("sudo sh -c ")
        script = _script(cmd)
        assert 'exec 9>"$D/nettoyage.lock" && flock -n 9 || exit 75' in script
        assert ".htpasswd" not in script and "mdp-depot" not in script
        assert "rm -r" not in script and "prune" not in script and "forget" not in script
        assert "down" not in script.split()
    maj = _script(mj.build_maj_recepteur_cmd(D))
    # Jamais pendant un accès du principal ; compose réécrit par la fonction du parcours.
    assert f"pgrep -u {cr.UTILISATEUR_TUNNEL}" in maj
    assert shlex.quote(ci.compose_rest_server(D)) in maj
    assert "--force-recreate" not in maj
    with pytest.raises(ValueError):
        mj.build_maj_recepteur_cmd("/tmp/x y")


def test_commandes_du_principal_sans_effacement():
    for cmd in (mj.build_maj_principal_cmd(), mj.build_retour_principal_cmd()):
        assert cr.verifier_commande_principal(cmd) == cmd
        script = _script(cmd)
        assert script.split("\n")[1] == cr.debut_script_verrou()
        assert "sudo" not in script
    maj = _script(mj.build_maj_principal_cmd())
    assert ci.script_installer_binaire() in maj and f"docker pull {cr.IMAGE_RESTIC}" in maj


def test_messages():
    assert mj.message_geste(0, mj.MARQUE_OK + "\n") == ("Mise à jour faite et vérifiée.", "reussite")
    assert mj.message_geste(0, mj.MARQUE_OK, retour=True)[1] == "reussite"
    # Code 0 sans marque : rien n'est prouvé.
    assert mj.message_geste(0, "")[1] == "probleme"
    assert "remise en place" in mj.message_geste(mj.CODE_REMIS_COMME_AVANT)[0]
    assert "accède au coffre" in mj.message_geste(mj.CODE_TUNNEL_OUVERT)[0]
    assert mj.message_geste(-1)[1] == "probleme"


def test_reponses_factices():
    for cmd in (mj.build_maj_recepteur_cmd(D), mj.build_retour_recepteur_cmd(D),
                mj.build_maj_nettoyage_cmd(D), mj.build_retour_nettoyage_cmd(D),
                mj.build_maj_principal_cmd(), mj.build_retour_principal_cmd()):
        reponse = _reponse_factice(cmd)
        assert reponse is not None and mj.MARQUE_OK in reponse[0] and reponse[1] == 0
    cible = ce.lire_etat(_fixture("coffre_etat.txt")).reglages.cible
    sortie, code = _reponse_factice(ci.build_test_liaison_cmd(cible))
    assert ci.lire_test_liaison(code, sortie).reussi
    sortie, _code = _reponse_factice(mj.build_version_latest_cmd(mj.DEPOT_REST_SERVER, "sha256:" + "a" * 64))
    assert mj.updates.parse_latest_version(sortie) == mj.VERSION_REST_SERVER
    sortie, _code = _reponse_factice(mj.build_version_latest_cmd(mj.DEPOT_RESTIC, ""))
    assert mj.updates.parse_latest_version(sortie) == cr.VERSION_RESTIC


# --------------------------------------------------- scripts exécutés pour de vrai
def _faux_outils(racine: Path) -> tuple[Path, dict]:
    """`docker` factice qui garde l'état du conteneur dans `etat/`, et
    `flock`, `pgrep`, `realpath`, `sleep` réduits à l'essentiel."""
    bin_dir, etat = racine / "bin", racine / "etat"
    bin_dir.mkdir()
    etat.mkdir()
    outils = {
        "docker": (
            "#!/bin/sh\n"
            'E="$ETAT"\n'
            'case "$1" in\n'
            "  inspect)\n"
            '    case "$3" in\n'
            '      *State.Status*) cat "$E/status" 2>/dev/null ;;\n'
            '      *Config.Image*) cat "$E/image" 2>/dev/null ;;\n'
            '      *Config.Env*) cat "$E/options" 2>/dev/null ;;\n'
            '      *Mounts*) cat "$E/montage" 2>/dev/null ;;\n'
            "    esac ;;\n"
            "  compose)\n"
            "    img=$(sed -n 's/^ *image: *//p' \"$3\")\n"
            '    printf "%s\\n" "$img" > "$E/image"\n'
            "    sed -n 's/^ *- \"\\(OPTIONS=.*\\)\"$/\\1/p' \"$3\" > \"$E/options\"\n"
            '    if [ -f "$E/casse" ] && grep -qxF "$img" "$E/casse"; then echo exited > "$E/status";'
            ' else echo running > "$E/status"; fi ;;\n'
            # Comme le vrai : sans colonne PID, `docker top` échoue. Sans
            # fichier `args`, il ne répond rien (lecture impossible).
            '  top)\n'
            '    case " $* " in *" -o pid,"*) ;; *) echo "Couldn\'t find PID field in ps output" >&2; exit 1 ;; esac\n'
            '    [ -f "$E/args" ] || exit 1\n'
            '    echo "PID COMMAND"; sed "s/^/4242 /" "$E/args" ;;\n'
            '  pull) [ -f "$E/pull_ko" ] && exit 1; echo "$2" >> "$E/tirees" ;;\n'
            '  run) echo "restic ${3##*:} compiled with go1.24 on linux/amd64" ;;\n'
            "esac\n"
        ),
        "flock": "#!/bin/sh\nexit 0\n",
        "pgrep": '#!/bin/sh\n[ -f "$ETAT/tunnel" ]\n',
        "realpath": '#!/bin/sh\nfor a; do :; done\nprintf "%s\\n" "$a"\n',
        "sleep": "#!/bin/sh\nexit 0\n",
    }
    for nom, contenu in outils.items():
        (bin_dir / nom).write_text(contenu, newline="\n", encoding="utf-8")
        (bin_dir / nom).chmod(0o755)
    env = dict(os.environ, ETAT=etat.as_posix(),
               PATH=f"{bin_dir.as_posix()}:{os.environ.get('PATH', '')}")
    return etat, env


def _lancer(cmd: str, env: dict, dossier: Path | None = None) -> subprocess.CompletedProcess:
    """Les commandes sont fabriquées pour `D` (les chemins Windows du dossier
    temporaire sont refusés, à raison) puis jouées dans `dossier`."""
    script = _script(cmd)
    if dossier is not None:
        script = script.replace(D, dossier.as_posix())
    return subprocess.run([SH, "-c", script], env=env, capture_output=True, text=True)


def _ici(texte: str, dossier: Path) -> str:
    return texte.replace(D, dossier.as_posix())


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_recepteur_mis_a_jour_puis_remis():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _ici(ci.compose_rest_server(D), dossier).replace(
            cr.IMAGE_REST_SERVER, "restic/rest-server:0.14.0")
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))

        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == 0 and mj.MARQUE_OK in res.stdout
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == _ici(ci.compose_rest_server(D), dossier)
        assert (dossier / "compose.yaml.precedent").read_text(encoding="utf-8") == ancien
        assert (etat / "image").read_text(encoding="utf-8").strip() == cr.IMAGE_REST_SERVER

        res = _lancer(mj.build_retour_recepteur_cmd(D), env, dossier)
        assert res.returncode == 0 and mj.MARQUE_OK in res.stdout
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien
        assert (etat / "image").read_text(encoding="utf-8").strip() == "restic/rest-server:0.14.0"


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_recepteur_qui_ne_demarre_pas_est_remis_comme_avant():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _ici(ci.compose_rest_server(D), dossier).replace(
            cr.IMAGE_REST_SERVER, "restic/rest-server:0.14.0")
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "casse").write_text(cr.IMAGE_REST_SERVER)

        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_REMIS_COMME_AVANT
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien
        assert (etat / "image").read_text(encoding="utf-8").strip() == "restic/rest-server:0.14.0"
        assert (etat / "status").read_text(encoding="utf-8").strip() == "running"


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_recepteur_jamais_pendant_un_acces_du_principal():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        (dossier / "compose.yaml").write_text("ancien\n", newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "tunnel").write_text("")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_TUNNEL_OUVERT
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == "ancien\n"
        assert not (dossier / "compose.yaml.precedent").exists()


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_retour_refuse_une_copie_sans_protection():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        (dossier / "compose.yaml").write_text(_ici(ci.compose_rest_server(D), dossier), newline="\n", encoding="utf-8")
        copie = _ici(ci.compose_rest_server(D), dossier).replace("--append-only ", "")
        (dossier / "compose.yaml.precedent").write_text(copie, newline="\n", encoding="utf-8")
        _etat, env = _faux_outils(Path(racine))
        res = _lancer(mj.build_retour_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_COPIE_DOUTEUSE
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == _ici(ci.compose_rest_server(D), dossier)


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_nettoyage_mis_a_jour_puis_remis():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _ici(cs.generer_script_nettoyage(D, "principal", cr.Retention()), dossier).replace(
            cr.IMAGE_RESTIC, "restic/restic:0.19.0")
        assert ancien.count("restic/restic:0.19.0") >= 2
        (dossier / cs.SCRIPT_NETTOYAGE).write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))

        res = _lancer(mj.build_maj_nettoyage_cmd(D), env, dossier)
        assert res.returncode == 0 and mj.MARQUE_OK in res.stdout
        nouveau = (dossier / cs.SCRIPT_NETTOYAGE).read_text(encoding="utf-8")
        assert nouveau == _ici(cs.generer_script_nettoyage(D, "principal", cr.Retention()), dossier)
        assert (dossier / (cs.SCRIPT_NETTOYAGE + ".precedent")).read_text(encoding="utf-8") == ancien
        assert cr.IMAGE_RESTIC in (etat / "tirees").read_text(encoding="utf-8")

        res = _lancer(mj.build_retour_nettoyage_cmd(D), env, dossier)
        assert res.returncode == 0
        assert (dossier / cs.SCRIPT_NETTOYAGE).read_text(encoding="utf-8") == ancien


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_retour_du_principal_remet_binaire_et_conteneur():
    with tempfile.TemporaryDirectory() as racine:
        home = Path(racine) / "home"
        coffre = home / ".coffre-hors-site"
        (coffre / "bin").mkdir(parents=True)
        for nom, version in (("restic", cr.VERSION_RESTIC), ("restic.precedent", "0.19.0")):
            (coffre / "bin" / nom).write_text(
                f"#!/bin/sh\necho 'restic {version} compiled with go1.24 on linux/amd64'\n",
                newline="\n", encoding="utf-8")
            (coffre / "bin" / nom).chmod(0o755)
        envoi = f"docker run --rm {cr.IMAGE_RESTIC} backup\ndocker run {cr.IMAGE_RESTIC} x\n"
        (coffre / cs.SCRIPT_ENVOI).write_text(envoi, newline="\n", encoding="utf-8")
        _etat, env = _faux_outils(Path(racine))
        env["HOME"] = home.as_posix()

        res = _lancer(mj.build_retour_principal_cmd(), env)
        assert res.returncode == 0 and mj.MARQUE_OK in res.stdout
        assert "0.19.0" in (coffre / "bin" / "restic").read_text(encoding="utf-8")
        assert (coffre / cs.SCRIPT_ENVOI).read_text(encoding="utf-8") == envoi.replace(
            cr.IMAGE_RESTIC, "restic/restic:0.19.0")


# ------------------------------------------- contre-relecture du 27/12/2026 (M1 à M5)
def _compose_ancien(dossier: Path) -> str:
    return _ici(ci.compose_rest_server(D), dossier).replace(
        cr.IMAGE_REST_SERVER, "restic/rest-server:0.14.0")


def test_protections_lues_sur_le_programme_qui_tourne():
    """M3 : la ligne de commande réelle prime sur la variable OPTIONS."""
    options = "OPTIONS=--append-only --private-repos"
    assert mj.protections_actives("", options)
    assert not mj.protections_actives("", "OPTIONS=--private-repos")
    assert mj.protections_actives("rest-server --path /data --append-only --private-repos", options)
    # OPTIONS correcte, mais le programme ne l'a pas reçue : refusé.
    assert not mj.protections_actives("rest-server --path /data --append-only", options)
    # Les deux options sur deux processus différents ne prouvent rien.
    assert not mj.protections_actives("a --append-only\nb --private-repos", options)
    sections = {"options-recepteur": options, "args-recepteur": "rest-server --append-only"}
    assert not mj.lire_versions_second(sections).protections
    lecture = "\n".join(mj.lignes_lecture_second("x"))
    assert "docker top gs-coffre-rest-server -o pid,args 2>/dev/null\n" in lecture + "\n"


def test_programme_sans_protections_alors_que_options_les_annonce():
    """Relecture des corrections, N1/N2 : la sortie entière de `docker top`
    (en-tête et PID compris) est lue ; un programme lancé sans ses options
    n'est pas « protégé » parce que OPTIONS les annonce."""
    sections = {
        "image-recepteur": "restic/rest-server:0.15.0",
        "options-recepteur": "OPTIONS=--append-only --private-repos",
        "args-recepteur": "PID                 COMMAND\n4242                rest-server --path /data",
    }
    assert not mj.lire_versions_second(sections).protections
    sections["args-recepteur"] = ("PID   COMMAND\n4242  rest-server --path /data "
                                  "--append-only --private-repos")
    assert mj.lire_versions_second(sections).protections


def test_message_protections_declarees_seulement():
    """M3 : sans lecture du programme, la réussite dit ce qui n'est pas prouvé."""
    ok = mj.message_geste(0, f"{mj.MARQUE_PROTECTIONS} reelle\n{mj.MARQUE_OK}\n")
    assert ok == ("Mise à jour faite et vérifiée.", "reussite")
    declare = mj.message_geste(0, f"{mj.MARQUE_PROTECTIONS} declaree\n{mj.MARQUE_OK}\n")
    assert declare[1] == "reussite" and "Vérifier la liaison" in declare[0]


def test_messages_justes_selon_ce_qui_a_change():
    """M2 et M4 : un téléchargement raté ne prétend plus avoir remis quoi que ce soit."""
    assert "rien n'a été changé" in mj.message_geste(mj.CODE_TELECHARGEMENT)[0]
    assert "remise" not in mj.message_geste(mj.CODE_TELECHARGEMENT)[0]
    assert "revenez" in mj.message_geste(mj.CODE_BINAIRE_INATTENDU)[0]
    assert "Rien n'a changé" in mj.message_geste(mj.CODE_RETOUR_ANNULE, retour=True)[0]
    assert mj.message_geste(mj.CODE_ECHEC_RETOUR, retour=True)[0].startswith("DANGER")


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_recepteur_dont_le_programme_perd_ses_protections_est_remis():
    """M3 : OPTIONS correcte mais programme lancé sans `--private-repos`."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _compose_ancien(dossier)
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "args").write_text("rest-server --path /data --append-only\n", encoding="utf-8")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        # Le faux programme perd l'option quelle que soit l'image : l'ancien
        # compose est remis, mais ne passe pas non plus (F2) : DANGER signalé.
        assert res.returncode == mj.CODE_REMIS_SANS_MARCHE
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien

        (etat / "args").write_text("rest-server --path /data --append-only --private-repos\n",
                                   encoding="utf-8")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == 0 and f"{mj.MARQUE_PROTECTIONS} reelle" in res.stdout


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_recepteur_telechargement_rate_ne_change_rien():
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _compose_ancien(dossier)
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "pull_ko").write_text("")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_TELECHARGEMENT
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien
        assert not (dossier / "compose.yaml.precedent").exists()


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_retour_rate_du_recepteur_remet_la_version_d_avant_le_retour():
    """M4 : la version précédente ne démarre pas, celle d'avant le retour est remise."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        actuel = _ici(ci.compose_rest_server(D), dossier)
        (dossier / "compose.yaml").write_text(actuel, newline="\n", encoding="utf-8")
        (dossier / "compose.yaml.precedent").write_text(
            _compose_ancien(dossier), newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "casse").write_text("restic/rest-server:0.14.0\n", encoding="utf-8")
        res = _lancer(mj.build_retour_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_RETOUR_ANNULE
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == actuel
        assert (etat / "image").read_text(encoding="utf-8").strip() == cr.IMAGE_REST_SERVER
        assert (etat / "status").read_text(encoding="utf-8").strip() == "running"

        # Aucune des deux ne repart : seulement là, le code « réception coupée ».
        (etat / "casse").write_text(f"restic/rest-server:0.14.0\n{cr.IMAGE_REST_SERVER}\n",
                                    encoding="utf-8")
        res = _lancer(mj.build_retour_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_ECHEC_RETOUR


def _binaires(coffre: Path, versions: dict[str, str]) -> None:
    (coffre / "bin").mkdir(parents=True, exist_ok=True)
    for nom, version in versions.items():
        (coffre / "bin" / nom).write_text(
            f"#!/bin/sh\necho 'restic {version} compiled with go1.24 on linux/amd64'\n",
            newline="\n", encoding="utf-8")
        (coffre / "bin" / nom).chmod(0o755)


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_principal_relance_a_moitie_garde_la_copie():
    """M1 : binaire déjà neuf (mise à jour restée à moitié) : ni le binaire ni
    sa copie ne sont touchés, le retour arrière reste possible."""
    with tempfile.TemporaryDirectory() as racine:
        home = Path(racine) / "home"
        coffre = home / ".coffre-hors-site"
        _binaires(coffre, {"restic": cr.VERSION_RESTIC, "restic.precedent": "0.19.0"})
        _etat, env = _faux_outils(Path(racine))
        env["HOME"] = home.as_posix()
        res = _lancer(mj.build_maj_principal_cmd(), env)
        assert res.returncode == 0 and mj.MARQUE_OK in res.stdout
        assert "0.19.0" in (coffre / "bin" / "restic.precedent").read_text(encoding="utf-8")
        assert cr.VERSION_RESTIC in (coffre / "bin" / "restic").read_text(encoding="utf-8")


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_principal_conteneur_absent_ne_change_rien():
    """M2 : le conteneur est téléchargé avant le binaire : un échec ne laisse
    rien de changé, ce que dit le message."""
    with tempfile.TemporaryDirectory() as racine:
        home = Path(racine) / "home"
        coffre = home / ".coffre-hors-site"
        _binaires(coffre, {"restic": "0.19.0"})
        etat, env = _faux_outils(Path(racine))
        (etat / "pull_ko").write_text("")
        env["HOME"] = home.as_posix()
        res = _lancer(mj.build_maj_principal_cmd(), env)
        assert res.returncode == mj.CODE_TELECHARGEMENT
        assert "0.19.0" in (coffre / "bin" / "restic").read_text(encoding="utf-8")
        assert not (coffre / "bin" / "restic.precedent").exists()


# ---------------------------------------------- contre-relecture du 27/12/2026 (F1 à F10)
def test_danger_sans_bouton_renvoie_au_parcours():
    """F1 : récepteur plus récent que l'appli ET sans protections : pas de
    bouton, donc la phrase ne renvoie pas à « cette carte » seule."""
    v = mj.VersionsSecond(recepteur="9.9.9", protections=False)
    assert not mj.recepteur_a_mettre_a_jour(v)
    texte, niveau = mj.phrase_recepteur(v, True)
    assert niveau == "probleme" and texte.startswith("DANGER")
    assert "mettez l'appli à jour" in texte and "Installer le récepteur" in texte


def test_revenir_ne_fait_jamais_avancer():
    """F4 : copie plus récente que la version en place (mise à jour
    interrompue) : pas de bouton « Revenir »."""
    assert not mj.retour_recepteur_possible(mj.VersionsSecond(
        recepteur="0.14.0", precedent_recepteur="0.15.0"))
    assert mj.retour_recepteur_possible(mj.VersionsSecond(
        recepteur="0.15.0", precedent_recepteur="0.14.0"))
    assert not mj.retour_nettoyage_possible(mj.VersionsSecond(
        nettoyage="0.19.0", precedent_nettoyage="0.20.0"))
    assert mj.retour_nettoyage_possible(mj.VersionsSecond(
        nettoyage="0.20.0", precedent_nettoyage="0.19.0"))
    assert not mj.retour_recepteur_possible(mj.VersionsSecond(recepteur="0.15.0"))


def test_recherche_quand_docker_hub_est_en_retard():
    """F8 : « latest » plus ancienne que la validée n'est pas « la dernière »."""
    texte, niveau = mj.phrase_recherche("restic", "0.19.0", "0.20.0", "https://x")
    assert niveau == "info" and "plus ancienne" in texte
    assert mj.phrase_recherche("restic", "0.20.0", "0.20.0", "https://x")[1] == "reussite"


def test_version_des_envois_et_ecart_entre_serveurs():
    """F10 : la liste des versions dit avec quel restic le principal envoie."""
    etat = rc.lire(_fixture("coffre_recu.txt"))
    assert mj.version_des_envois(etat.versions) == cr.VERSION_RESTIC
    assert mj.phrase_ecart(cr.VERSION_RESTIC, cr.VERSION_RESTIC) == ("", "")
    assert mj.phrase_ecart("0.19.0", "") == ("", "")
    texte, niveau = mj.phrase_ecart("0.19.0", "0.20.0")
    assert niveau == "info" and "0.19.0" in texte and "0.20.0" in texte
    assert cr._programme("restic 0.18.1-dev (v0.18.1-188-g3e6b5c34c)") == "0.18.1"
    assert cr._programme(None) == ""


def test_messages_des_nouveaux_codes():
    assert mj.message_geste(mj.CODE_REMIS_SANS_MARCHE)[0].startswith("DANGER")
    assert "pgrep" in mj.message_geste(mj.CODE_OUTIL_ABSENT)[0]
    assert "dossier vide" in mj.message_geste(mj.CODE_MONTAGE)[0]


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_remise_qui_ne_repart_pas_est_signalee():
    """F2 : nouvelle version ET ancienne cassées : code 88, plus « remis »."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _compose_ancien(dossier)
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "casse").write_text(f"{cr.IMAGE_REST_SERVER}\nrestic/rest-server:0.14.0\n",
                                    encoding="utf-8")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_REMIS_SANS_MARCHE
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_sans_pgrep_rien_ne_change():
    """F3 : pgrep absent : refusé, au lieu de laisser passer."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _compose_ancien(dossier)
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        _etat, env = _faux_outils(Path(racine))
        (Path(racine) / "bin" / "pgrep").unlink()
        # Un éventuel pgrep du système ne doit pas être trouvé.
        env["PATH"] = (Path(racine) / "bin").as_posix() + ":/usr/bin:/bin"
        if subprocess.run([SH, "-c", "command -v pgrep"], env=env,
                          capture_output=True).returncode == 0:
            pytest.skip("pgrep présent dans le système")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_OUTIL_ABSENT
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_dossier_des_donnees_different_refuse():
    """F9 : compose retouché ou conteneur monté ailleurs : rien n'est réécrit."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        retouche = _compose_ancien(dossier).replace("/donnees:/data", "/ailleurs:/data")
        (dossier / "compose.yaml").write_text(retouche, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_MONTAGE
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == retouche

        ancien = _compose_ancien(dossier)
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        (etat / "montage").write_text("/srv/autre/donnees", encoding="utf-8")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == mj.CODE_MONTAGE
        assert not (dossier / "compose.yaml.precedent").exists()

        (etat / "montage").write_text(f"{dossier.as_posix()}/donnees", encoding="utf-8")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode == 0 and mj.MARQUE_OK in res.stdout


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_verification_refuse_un_programme_sans_protections():
    """Relecture des corrections : OPTIONS correcte, programme lancé sans
    aucune des deux options : la vérification échoue (plus de repli sur
    OPTIONS puisque `docker top -o pid,args` répond)."""
    with tempfile.TemporaryDirectory() as racine:
        dossier = Path(racine) / "coffre"
        dossier.mkdir()
        ancien = _compose_ancien(dossier)
        (dossier / "compose.yaml").write_text(ancien, newline="\n", encoding="utf-8")
        etat, env = _faux_outils(Path(racine))
        (etat / "args").write_text("rest-server --path /data\n", encoding="utf-8")
        res = _lancer(mj.build_maj_recepteur_cmd(D), env, dossier)
        assert res.returncode in (mj.CODE_REMIS_COMME_AVANT, mj.CODE_REMIS_SANS_MARCHE)
        assert "COFFRE_MAJ_OK" not in res.stdout
        assert (dossier / "compose.yaml").read_text(encoding="utf-8") == ancien


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_faux_docker_refuse_top_sans_pid():
    with tempfile.TemporaryDirectory() as racine:
        etat, env = _faux_outils(Path(racine))
        (etat / "args").write_text("rest-server --append-only --private-repos\n", encoding="utf-8")
        assert subprocess.run([SH, "-c", "docker top x -o args"], env=env,
                              capture_output=True).returncode != 0
        sortie = subprocess.run([SH, "-c", "docker top x -o pid,args"], env=env,
                                capture_output=True, text=True).stdout
        assert mj.protections_actives(sortie, "")
