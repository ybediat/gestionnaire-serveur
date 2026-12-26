"""tests/test_coffre_installation.py — Mise en place du coffre hors-site :
réglages, commandes des deux serveurs, scripts d'essai exécutés avec de faux
outils, et parcours « Coffre hors-site »."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import core.coffre_installation as ci
import core.coffre_restic as cr
from core.parcours import charger_tous_les_parcours

SH = shutil.which("sh")


def _reglages(**champs):
    base = dict(host="192.168.1.20", port=2222, dossier_second="/mnt/sauvegardes/coffre")
    base.update(champs)
    return ci.ReglagesCoffre(**base)


# --------------------------------------------------------------------------- #
#                                  Réglages                                    #
# --------------------------------------------------------------------------- #
def test_reglages_aller_retour():
    r = _reglages(url_kuma="https://kuma.exemple/api/push/abc", limite_envoi_kio=500,
                  horaire_envoi=(3, 15), retention=cr.Retention(10, 8, 12))
    relu = ci.lire_reglages(ci.ecrire_reglages(r))
    assert relu == r
    assert relu.cible == cr.CibleCoffre("192.168.1.20", 2222)


def test_reglages_tolerants_sauf_adresse():
    relu = ci.lire_reglages('{"host": "\u00a0serveur.exemple.fr ", "port": "abc", '
                            '"dossier_second": "/etc/coffre", "horaire_envoi": [99, 0]}')
    assert relu.host == "serveur.exemple.fr"
    assert relu.port == 22
    assert relu.dossier_second == ci.DOSSIER_SECOND_DEFAUT   # /etc refusé
    assert relu.horaire_envoi == (4, 30)
    assert ci.lire_reglages('{"port": 22}') is None
    assert ci.lire_reglages("") is None
    assert ci.lire_reglages("pas du json") is None


def test_dossier_second_refuse_espaces_et_systeme():
    for mauvais in ("/srv/mon coffre", "/etc/coffre", "relatif", "/srv/c'ffre"):
        with pytest.raises(ValueError):
            ci.valider_dossier_second(mauvais)
    assert ci.valider_dossier_second("/srv/coffre/") == "/srv/coffre"


def test_url_kuma():
    r = _reglages()
    assert ci.avec_url_kuma(r, "").url_kuma == ""
    assert ci.avec_url_kuma(r, "https://k.exemple/api/push/x?status=up").url_kuma.startswith("https://")
    with pytest.raises(ValueError):
        ci.avec_url_kuma(r, "pas une adresse")


# --------------------------------------------------------------------------- #
#                         Commandes du second serveur                          #
# --------------------------------------------------------------------------- #
def test_compose_rest_server_local_et_ajout_seulement():
    compose = ci.compose_rest_server("/srv/coffre")
    assert f'"127.0.0.1:{cr.PORT_REST}:8000"' in compose
    assert "--append-only --private-repos" in compose
    assert "/srv/coffre/donnees:/data" in compose
    assert cr.IMAGE_REST_SERVER in compose


def test_un_seul_sudo_et_secret_jamais_en_argument():
    mdp = cr.generer_mot_de_passe()
    commandes = [
        ci.build_preparer_recepteur_cmd("/srv/coffre"),
        ci.build_compte_rest_cmd("/srv/coffre"),
        ci.build_demarrer_recepteur_cmd("/srv/coffre"),
        ci.build_ecrire_mdp_second_cmd("/srv/coffre"),
        ci.build_installer_nettoyage_cmd(_reglages()),
    ]
    for cmd in commandes:
        assert cmd.startswith("sudo ")
        assert len(re.findall(r"\bsudo\b", cmd)) == 1
        assert mdp not in cmd
    # htpasswd lit le mot de passe sur l'entrée standard.
    assert "--entrypoint htpasswd" in ci.build_compte_rest_cmd("/srv/coffre")
    assert " -B -i -c /data/.htpasswd " in ci.build_compte_rest_cmd("/srv/coffre")


def test_compte_tunnel_n_ouvre_que_le_recepteur():
    cle = "ssh-ed25519 " + _blob_ed25519() + " test"
    cmd = ci.build_compte_tunnel_cmd(cle)
    assert f'permitopen="127.0.0.1:{cr.PORT_REST}"' in cmd
    assert "restrict," in cmd and "nologin" in cmd
    assert "backupdrop" not in cmd
    with pytest.raises(ValueError):
        ci.build_compte_tunnel_cmd("ssh-rsa AAAA test")


def _blob_ed25519() -> str:
    import base64
    return base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + b"\x01" * 32).decode()


def test_nettoyage_refuse_sans_mot_de_passe_ni_jq():
    cmd = ci.build_installer_nettoyage_cmd(_reglages())
    assert ci.MARQUE_MDP_ABSENT in cmd and ci.MARQUE_JQ_ABSENT in cmd
    assert "/etc/cron.d/gestionnaire-serveur-coffre.tmp" in cmd
    assert ci.expliquer_echec_nettoyage(ci.MARQUE_JQ_ABSENT).startswith("L'outil jq")


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_scripts_syntaxe_sh():
    cible = cr.CibleCoffre("192.168.1.20")
    for script in (ci.script_installer_binaire(), ci.script_init_depot(cible),
                   ci.script_test_liaison(cible)):
        res = subprocess.run([SH, "-n", "-c", script], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr
    for cmd in (ci.build_installer_nettoyage_cmd(_reglages()),
                ci.build_compte_tunnel_cmd("ssh-ed25519 " + _blob_ed25519())):
        interne = cmd.split("sudo sh -c ", 1)[1]
        res = subprocess.run([SH, "-n", "-c", f"eval set -- {interne}; printf %s \"$1\" | {SH} -n"],
                             capture_output=True, text=True)
        assert res.returncode == 0, res.stderr


# --------------------------------------------------------------------------- #
#             Scripts du principal exécutés avec de faux ssh / restic          #
# --------------------------------------------------------------------------- #
_ID = "d" * 64


def _environnement(tmp_path, *, ssh_code=0, forget_code=1, cat_config_code=0):
    bin_ = tmp_path / "faux"
    bin_.mkdir()
    appels = tmp_path / "appels.txt"
    ssh = bin_ / "ssh"
    ssh.write_text(f'#!/bin/sh\necho "ssh $*" >> {appels.as_posix()}\nexit {ssh_code}\n',
                   encoding="utf-8", newline="\n")
    ssh.chmod(0o755)
    # Verrou toujours libre : seul le contenu du script est essayé ici.
    flock = bin_ / "flock"
    flock.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    flock.chmod(0o755)
    home = tmp_path / "home"
    coffre = home / ".coffre-hors-site"
    (coffre / "bin").mkdir(parents=True)
    (coffre / "acces-depot").write_text("", encoding="utf-8")
    restic = coffre / "bin" / "restic"
    restic.write_text(
        "#!/bin/sh\n"
        f'echo "restic $*" >> {appels.as_posix()}\n'
        'case "$*" in\n'
        f"  'cat config') exit {cat_config_code} ;;\n"
        "  init) exit 0 ;;\n"
        f"  *backup*) echo '{{\"message_type\":\"summary\",\"snapshot_id\":\"{_ID}\"}}' ;;\n"
        f"  forget*) exit {forget_code} ;;\n"
        "  'cat snapshot'*) exit 0 ;;\n"
        "esac\n",
        encoding="utf-8", newline="\n",
    )
    restic.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}")
    return env, appels


def _lancer(script, env):
    return subprocess.run([SH, "-c", script], env=env, capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_test_liaison_suppression_refusee(tmp_path):
    env, appels = _environnement(tmp_path, forget_code=1)
    res = _lancer(ci.script_test_liaison(cr.CibleCoffre("h")), env)
    resultat = ci.lire_test_liaison(res.returncode, res.stdout)
    assert resultat.reussi, res.stdout + res.stderr
    assert resultat.version == _ID[:8]
    texte = Path(appels).read_text()
    assert f"restic forget {_ID}" in texte
    assert texte.strip().splitlines()[-1].startswith("ssh -S")   # tunnel refermé


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_test_liaison_suppression_acceptee_est_un_echec(tmp_path):
    env, _appels = _environnement(tmp_path, forget_code=0)
    res = _lancer(ci.script_test_liaison(cr.CibleCoffre("h")), env)
    resultat = ci.lire_test_liaison(res.returncode, res.stdout)
    assert not resultat.reussi and "DANGER" in resultat.message


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_test_liaison_tunnel_ferme(tmp_path):
    env, appels = _environnement(tmp_path, ssh_code=255)
    res = _lancer(ci.script_test_liaison(cr.CibleCoffre("h")), env)
    resultat = ci.lire_test_liaison(res.returncode, res.stdout)
    assert not resultat.reussi and "tunnel" in resultat.message
    assert not any(l.startswith("restic ") for l in Path(appels).read_text().splitlines())


@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("existe,marque", [(0, ci.MARQUE_DEPOT_EXISTANT), (1, ci.MARQUE_DEPOT_CREE)])
def test_init_depot_jamais_deux_fois(tmp_path, existe, marque):
    env, appels = _environnement(tmp_path, cat_config_code=existe)
    res = _lancer(ci.script_init_depot(cr.CibleCoffre("h")), env)
    assert res.returncode == 0 and marque in res.stdout
    assert ("restic init" in Path(appels).read_text()) == (existe != 0)


@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("existe,code,marque", [
    (0, 0, ci.MARQUE_DEPOT_EXISTANT),
    (12, ci.CODE_MDP_REFUSE, ci.MARQUE_MDP_REFUSE),
])
def test_verifier_depot_ne_cree_jamais(tmp_path, existe, code, marque):
    """Rebrancher un coffre existant : bon mot de passe → ouvert ; mauvais →
    code 12, et JAMAIS de `init` (il créerait un second dépôt)."""
    env, appels = _environnement(tmp_path, cat_config_code=existe)
    res = _lancer(ci.script_verifier_depot(cr.CibleCoffre("h")), env)
    assert res.returncode == code and marque in res.stdout
    texte = Path(appels).read_text()
    assert "restic init" not in texte
    assert texte.strip().splitlines()[-1].startswith("ssh -S")   # tunnel refermé


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_verifier_depot_recepteur_en_panne_n_accuse_pas_le_mot_de_passe(tmp_path):
    env, _appels = _environnement(tmp_path, cat_config_code=1)
    res = _lancer(ci.script_verifier_depot(cr.CibleCoffre("h")), env)
    assert res.returncode == 1 and ci.MARQUE_MDP_REFUSE not in res.stdout
    assert "n'est pas en cause" in ci.expliquer_verification(res.returncode, res.stdout)


@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("code,garde", [(0, "nouveau"), (12, "ancien"), (1, "ancien")])
def test_mot_de_passe_essaye_ne_remplace_le_bon_qu_une_fois_verifie(tmp_path, code, garde):
    env, _appels = _environnement(tmp_path, cat_config_code=code)
    coffre = Path(env["HOME"]) / ".coffre-hors-site"
    (coffre / cr.FICHIER_MDP_DEPOT).write_text("ancien", encoding="utf-8")
    (coffre / ci.FICHIER_MDP_ESSAI).write_text("nouveau", encoding="utf-8")
    res = _lancer(ci.script_verifier_depot(cr.CibleCoffre("h"), essai=True), env)
    assert res.returncode == code, res.stdout + res.stderr
    assert (coffre / cr.FICHIER_MDP_DEPOT).read_text(encoding="utf-8") == garde
    assert not (coffre / ci.FICHIER_MDP_ESSAI).exists()


def test_expliquer_verification():
    assert "n'ouvre pas" in ci.expliquer_verification(12, ci.MARQUE_MDP_REFUSE)
    assert "tunnel" in ci.expliquer_verification(1, ci.MARQUE_TUNNEL_KO)
    assert "occupé" in ci.expliquer_verification(cr.CODE_DEJA_EN_COURS, "")
    assert "délai" in ci.expliquer_verification(-1, "")


def test_tout_acces_par_le_tunnel_prend_le_verrou():
    cible = cr.CibleCoffre("h")
    for script in (ci.script_init_depot(cible), ci.script_verifier_depot(cible),
                   ci.script_test_liaison(cible), ci.script_lire_liste(cible)):
        assert script.startswith(cr.debut_script_verrou())


def test_lire_liste_version_precise_ou_la_plus_recente():
    cible = cr.CibleCoffre("h")
    assert f"source:{cr.ELEMENT_LISTE} latest" in ci.script_lire_liste(cible)
    assert "ab" * 32 in ci.script_lire_liste(cible, "ab" * 32)
    with pytest.raises(ValueError):
        ci.script_lire_liste(cible, "x; rm")


def test_rebrancher_commandes():
    q = ci.build_depot_second_existe_cmd("/mnt/sauvegardes/coffre-hors-site", "principal")
    assert q.startswith("sudo sh -c ") and "donnees/principal/config" in q
    assert "mdp" not in q                       # aucun secret
    with pytest.raises(ValueError):
        ci.build_depot_second_existe_cmd("/mnt/sauvegardes/coffre", "a b")
    # Le mot de passe saisi n'est jamais écrit à la place du définitif.
    assert ci.FICHIER_MDP_ESSAI in ci.build_ecrire_mdp_essai_cmd()
    # Les deux commandes passent la garde du principal (rm -f d'un fichier permis).
    for essai in (False, True):
        cr.verifier_commande_principal(ci.build_verifier_depot_cmd(cr.CibleCoffre("h"), essai))


def test_suppression_seulement_dans_l_essai():
    """Hors du test « suppression refusée », aucune commande du principal
    ne contient `forget`."""
    cible = cr.CibleCoffre("h")
    assert "forget" not in ci.script_init_depot(cible)
    assert "forget" not in ci.script_installer_binaire()
    script = ci.script_test_liaison(cible)
    assert script.count(" forget ") == 1
    assert 'forget "$ID"' in script


# --------------------------------------------------------------------------- #
#                                  Parcours                                    #
# --------------------------------------------------------------------------- #
def _parcours():
    for parcours, _etat, _checks in charger_tous_les_parcours():
        if parcours.parcours_id == "coffre_hors_site":
            return parcours
    raise AssertionError("parcours coffre_hors_site non chargé")


def test_parcours_charge_et_actions_connues():
    from modules.coffre_parcours import MARQUEURS_FAKE  # noqa: F401 (import Qt OK)
    import modules.coffre_parcours as mcp
    actions = set(mcp.ActionsCoffre(None).actions())
    for etape in _parcours().etapes:
        if etape.type == "speciale":
            assert etape.action_id in actions, etape.etape_id


def test_parcours_requiert_existants_et_ordre():
    etapes = _parcours().etapes
    vus = set()
    for etape in etapes:
        for prerequis in etape.requiert:
            assert prerequis in vus, f"{etape.etape_id} requiert {prerequis} placé après"
        vus.add(etape.etape_id)


def test_parcours_cibles():
    cibles = {e.etape_id: e.cible for e in _parcours().etapes}
    assert cibles["recepteur"] == cibles["compte_tunnel"] == cibles["nettoyage"] == "distant"
    assert cibles["depot"] == cibles["envoi"] == "primaire"


def test_marqueurs_fake_couverts_par_les_checks():
    import modules.coffre_parcours as mcp
    import parcours.coffre_hors_site as p
    marqueurs_checks = {m for _rx, m in p.FAKE_CHECKS}
    for marqueur in mcp.MARQUEURS_FAKE.values():
        if marqueur == "coffre_test_ok":
            continue      # l'essai n'a pas de check : il se rejoue toujours
        assert marqueur in marqueurs_checks, marqueur


def test_actions_en_simulation_posent_leurs_marqueurs():
    """En --fake, chaque action réussit sans rien lancer et fait passer son
    check au vert (même fake à état que le reste des parcours)."""
    import modules.coffre_parcours as mcp
    import parcours.coffre_hors_site as p
    from core.parcours_fake import FakeParcoursSsh

    fake = FakeParcoursSsh(fake_etat=p.FAKE_ETAT, fake_checks=p.FAKE_CHECKS)

    class Page:
        _fake = True
        _ssh = fake
        _ssh_second = fake

    class Moteur:
        def __init__(self):
            self.reussies, self.echouees = [], []

        def emettre_sortie(self, _eid, _texte):
            pass

        def marquer_reussie(self, eid):
            self.reussies.append(eid)

        def marquer_echouee(self, eid, _texte=""):
            self.echouees.append(eid)

    moteur = Moteur()
    actions = mcp.ActionsCoffre(Page()).actions()
    speciales = [e for e in _parcours().etapes if e.type == "speciale"]
    for etape in speciales:
        actions[etape.action_id](moteur, etape)
    assert moteur.echouees == []
    assert moteur.reussies == [e.etape_id for e in speciales]
    for etape in speciales:
        if etape.check:
            assert fake.run(etape.check).exit_code == 0, etape.etape_id
