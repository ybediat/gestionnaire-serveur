"""tests/test_acces_services.py — « 3 - Accéder à ses services », parcours à voies.

Réorganisé le 12/10/2026 : un choix en tête (VPN seul, Pangolin, NPM + VPN +
Authelia), un tronc commun, des étapes par voie, et « Quitter l'ancienne voie »
qui arrête sans rien supprimer. Tests de DONNÉES (aucun Qt).
"""
import re

from core.parcours import voies_de
from core.reseaux import NOMS_FAMILLES
from parcours.acces_services import get_parcours


PARCOURS = get_parcours()
ETAPES = {e.etape_id: e for e in PARCOURS.etapes}


def _voie(voie_id):
    """Étapes affichées pour une voie : tronc commun + celles de la voie."""
    return [e for e in PARCOURS.etapes if not voies_de(e) or voie_id in voies_de(e)]


def _shells(etapes):
    return "\n".join(c.shell for e in etapes for c in e.commandes)


def test_trois_voies_recommandation_vpn_et_detection_sans_sudo():
    emb = PARCOURS.embranchement
    assert emb is not None
    assert [v.voie_id for v in emb.voies] == ["pangolin", "modulaire", "vpn"]
    assert emb.recommandee == "vpn"
    for v in emb.voies:
        assert v.detection and "sudo" not in v.detection, v.voie_id
    # Les trois questions qui aident à choisir.
    for terme in ("Pour qui", "nom de domaine", "CGNAT"):
        assert terme in emb.question


def test_chaque_etape_appartient_au_tronc_commun_ou_a_des_voies_connues():
    connues = {v.voie_id for v in PARCOURS.embranchement.voies}
    for e in PARCOURS.etapes:
        assert voies_de(e) <= connues, e.etape_id


def test_le_vpn_seul_ne_publie_rien():
    """Ni NPM, ni Pangolin, ni Authelia, ni site statique : seulement le tunnel."""
    ids = {e.etape_id for e in _voie("vpn")}
    assert not ids & {"npm", "pangolin", "authelia", "site_statique"}
    assert {"deployer", "pare_feu", "verification", "bilan_vpn"} <= ids


def test_la_voie_modulaire_assemble_npm_vpn_et_authelia():
    ids = [e.etape_id for e in _voie("modulaire")]
    for eid in ("npm", "npm_securiser", "npm_backup", "deployer", "authelia",
                "authelia_npm", "authelia_test", "site_publier_npm", "bilan_modulaire"):
        assert eid in ids, eid
    assert "pangolin" not in ids
    # Authelia s'installe après NPM (requiert), plus de condition « NPM présent ».
    assert ETAPES["authelia"].requiert == ("npm_securiser",)
    assert all(ETAPES[e].condition is None for e in ("authelia", "authelia_npm", "authelia_test"))


def test_la_voie_pangolin_n_installe_ni_npm_ni_wg_easy():
    ids = {e.etape_id for e in _voie("pangolin")}
    assert {"pangolin", "pangolin_init", "pangolin_brancher", "site_publier_pangolin",
            "bilan_pangolin"} <= ids
    assert not ids & {"npm", "deployer", "authelia"}


def test_quitter_l_ancienne_voie_arrete_sans_supprimer():
    for eid, voies, stacks in (("quitter_pangolin", {"vpn", "modulaire"}, ("pangolin",)),
                               ("quitter_modulaire", {"pangolin"}, ("npm", "wg-easy", "authelia"))):
        e = ETAPES[eid]
        assert voies_de(e) == voies, eid
        assert e.sensible, eid                       # confirmation, commande exacte affichée
        shell = _shells([e])
        assert "docker compose" in shell and " stop" in shell, eid
        for interdit in (" down", " rm ", "rm -", "volume"):
            assert interdit not in shell, (eid, interdit)
        for stack in stacks:
            assert stack in shell, (eid, stack)
        # Lectures sans sudo : non concernée si l'autre voie est absente.
        assert "sudo" not in e.condition and "sudo" not in e.check
        assert e.condition.startswith("! noms=$(docker ps -a "), eid
        assert ") || printf" in e.condition, eid          # illisible → concernée
        # Sans le groupe docker, `docker ps` échoue : le check doit alors
        # échouer aussi, jamais conclure « rien ne tourne » sans avoir lu.
        assert e.check.startswith("noms=$(docker ps ") and ") && !" in e.check, eid
        # Prévenir avant de couper un tunnel par lequel on est peut-être connecté.
        assert "accès de secours" in e.essentiel, eid


def test_quitter_la_voie_vpn_seul_ne_parle_pas_de_npm_installe():
    """wg-easy seul déclenche aussi `quitter_modulaire` : la phrase d'ouverture
    ne doit pas affirmer que la voie complète est installée."""
    e = ETAPES["quitter_modulaire"]
    assert "VPN seul" in e.essentiel
    assert "NPM + VPN + Authelia » est installée" not in e.essentiel


def test_l_acces_de_secours_est_pose_des_le_tronc_commun():
    e = ETAPES["decider_acces"]
    assert not voies_de(e)
    assert "accès de secours" in e.essentiel
    assert "### Toujours garder un accès de secours" in e.explication


def test_chaque_voie_finit_par_son_bilan_qui_se_connecte_a_quoi():
    for voie in ("vpn", "pangolin", "modulaire"):
        etapes = _voie(voie)
        assert etapes[-1].etape_id == f"bilan_{voie}", voie
        assert "| Qui, d'où | Comment |" in etapes[-1].explication, voie
        assert "L'application" in etapes[-1].explication, voie


def test_npm_rejoint_toutes_les_familles_et_garde_son_admin_sur_le_serveur():
    compose = _shells([ETAPES["npm"]])
    for famille in NOMS_FAMILLES:
        assert f"      - {famille}\n" in compose, famille
    for port in (80, 443):
        assert re.search(rf"^\s+- {port}:{port}\s*$", compose, re.MULTILINE), port
    assert "127.0.0.1:81:81" in compose
    assert "ufw allow 81" not in compose
    assert ETAPES["npm"].requiert == ("socle_docker",)


def test_la_garde_socle_est_une_sonde_sans_action():
    garde = ETAPES["socle_docker"]
    assert garde.check and not garde.commandes and not voies_de(garde)
    assert "sudo" not in garde.check
    for famille in NOMS_FAMILLES:
        assert famille in garde.check


def test_authelia_est_installee_par_une_action_speciale_et_verifiee_reellement():
    etape = ETAPES["authelia"]
    assert etape.type == "speciale"
    assert etape.action_id == "installer_authelia"
    assert ".oppela-authelia-v1" in etape.check
    assert "Health.Status" in etape.check
    assert "authelia config validate" in etape.check
    assert not etape.blocs


def test_brachement_npm_est_separe_du_test_fail_closed():
    npm = ETAPES["authelia_npm"]
    test = ETAPES["authelia_test"]
    assert npm.type == "manuelle"
    assert len(npm.blocs) == 2
    assert all("/data/nginx/snippets/" in b.contenu for b in npm.blocs)
    assert test.type == "speciale"
    assert test.action_id == "verifier_protection_authelia"
    assert test.requiert == ("authelia", "authelia_npm")


def test_site_statique_se_publie_avec_npm_comme_avec_pangolin_sur_la_meme_cible():
    """Brique 78 : un seul conteneur (`site-statique:80`, aucun port publié), deux
    publications, chacune réservée à sa voie."""
    site = ETAPES["site_statique"]
    assert voies_de(site) == {"pangolin", "modulaire"}
    compose = next(c.shell for c in site.commandes if "site-statique/compose.yaml" in c.shell
                   and "image:" in c.shell)
    assert "site-statique" in compose and "ports:" not in compose
    assert ":/usr/share/nginx/html:ro" in compose          # lecture seule
    assert "- web" in compose                              # famille de réseau
    npm, pangolin = ETAPES["site_publier_npm"], ETAPES["site_publier_pangolin"]
    assert voies_de(npm) == {"modulaire"} and voies_de(pangolin) == {"pangolin"}
    assert "Forward Hostname" in npm.explication and "`site-statique`" in npm.explication
    bloc = pangolin.blocs[0].contenu
    assert "hostname: site-statique" in bloc and "port: 80" in bloc
    assert "sso-enabled: false" in bloc
    assert npm.type == pangolin.type == "manuelle" and not npm.commandes and not pangolin.commandes
