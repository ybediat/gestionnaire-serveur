"""tests/test_audit.py — les règles d'audit (brique 32, lot I).

Comme pour la 31, la valeur des fixtures « serveur mal réglé » est ici, pas
dans une démo cliquable : **chaque fixture du jeu est lue par au moins un test**
et produit le verdict attendu. C'est ce qui justifie de les avoir écrites, et
c'est ce qui ne se dégrade pas avec le temps.

Le serveur simulé est volontairement fautif — deux conteneurs en `restart: no`,
Docker non activé au boot, pas de `log-opts`, un `-json.log` de 2,4 Go, un
journal systemd de 3,8 Go, un certificat proche de l'échéance, une règle UFW
orpheline, du SSH par mot de passe. Un audit qui ne trouve rien ne prouve rien.
"""
import re
import shlex
from datetime import datetime

import pytest

import regles_audit as ra
from core import audit_local, diagnostic
from core.backup_sources import ArchiveSpec, SourceSauvegarde
from core.fake_fixtures import FIXTURES
from core.parcours import substituer_jetons
from tests.conftest import lire_fixture

# Un instant fixe : sans lui, les règles de dates (certificats, sauvegardes,
# restauration) donneraient un résultat différent chaque jour.
MAINTENANT = datetime(2026, 7, 26, 10, 0, 0)


def _sortie(commande: str, fixture: str = "", texte: str = "", code: int = 0) -> ra.Sortie:
    contenu = lire_fixture(fixture) if fixture else texte
    return ra.Sortie(commande=commande, stdout=contenu, code=code)


def _juger(regle_id: str, sorties, **ctx) -> ra.ResultatRegle:
    regle = ra.regle(regle_id)
    assert regle is not None, regle_id
    contexte = ra.contexte(maintenant=MAINTENANT, **ctx)
    return regle.evaluer(sorties, contexte)


# ============================================================================
#                    1. LECTURE SEULE ET INTERDITS
# ============================================================================
# Même liste noire que la brique 31 : un audit complet doit pouvoir se lancer
# sans réfléchir sur un serveur en production.
# `prune` vise les commandes Docker : l'option `-prune` de `find` (qui empêche
# seulement de descendre dans `lost+found`) est de la lecture pure.
_INTERDITS_LECTURE_SEULE = [
    r"\brm\b", r"\brestart\b", r"\bstop\b", r"\btruncate\b", r">",
    r"(?<!-)\bprune\b", r"\bmkfs\b", r"\bmv\b", r"\btee\b", r"\bchmod\b",
]

_CONTEXTE_TEST = ra.contexte(
    domaines=["cloud.exemple.fr", "mail.exemple.fr"], maintenant=MAINTENANT
)


def _commandes_de(regle) -> list[str]:
    return [substituer_jetons(c, ra.jetons(_CONTEXTE_TEST))
            for c in regle.construire(_CONTEXTE_TEST)]


@pytest.mark.parametrize("regle", ra.REGLES, ids=[r.regle_id for r in ra.REGLES])
def test_aucune_regle_ne_modifie_le_serveur(regle):
    import re
    for commande in _commandes_de(regle):
        for motif in _INTERDITS_LECTURE_SEULE:
            assert not re.search(motif, commande), (
                f"{regle.regle_id} : commande non lecture-seule « {commande} »"
            )


# Les seules règles autorisées à demander root, et pourquoi :
#   * `logs_volumineux` : /var/lib/docker est en 0710 root:root ;
#   * `journal_systemd` : sans root, `journalctl --disk-usage` ne rapporte que
#                         le journal de l'utilisateur — quelques mégaoctets, et
#                         la règle conclurait « tout va bien » à tort ;
#   * `ports_exposes`   : `ufw status` refuse tout compte ordinaire ;
#   * `taille_des_services` : les dossiers de stacks sont créés en root par les
#                         parcours (`sudo mkdir -p`), donc `du` n'y voit rien
#                         sans lui. La page retombe sans sudo si besoin, et le
#                         parseur exploite alors la sortie partielle ;
#   * `ssh_durci`, `porte_de_secours` : `sshd_config.d/50-cloud-init.conf` est en
#                         0600 root (constaté sur un vrai Ubuntu) — sans sudo le
#                         `grep` saute ce fichier, qui porte souvent
#                         `PasswordAuthentication yes`.
#   * `disques_sains`   : `smartctl` ouvre le périphérique bloc, root obligatoire.
_REGLES_AVEC_SUDO = {"logs_volumineux", "journal_systemd", "ports_exposes",
                     "taille_des_services", "ssh_durci", "porte_de_secours",
                     "disques_sains"}


@pytest.mark.parametrize("regle", ra.REGLES, ids=[r.regle_id for r in ra.REGLES])
def test_sudo_reserve_aux_regles_qui_en_ont_besoin(regle):
    """Révisé le 26/07/2026 : trois règles rendaient un verdict faux ou vide
    sur un compte non root. Le mot de passe est demandé une fois par audit, et
    un refus les laisse « non applicable » sans bloquer les dix autres.

    Les autres règles doivent rester exécutables telles quelles — un `sudo`
    superflu coûterait une saisie pour rien.
    """
    for commande in _commandes_de(regle):
        if regle.regle_id in _REGLES_AVEC_SUDO and commande.startswith("sudo "):
            continue
        assert "sudo" not in commande, f"{regle.regle_id} : {commande[:70]}"


def test_les_regles_privilegiees_demandent_bien_root():
    """Le pendant du test ci-dessus : vérifie qu'on n'a pas oublié le `sudo`."""
    for regle_id in _REGLES_AVEC_SUDO:
        regle = next(r for r in ra.REGLES if r.regle_id == regle_id)
        assert any(c.startswith("sudo ") for c in _commandes_de(regle)), regle_id


@pytest.mark.parametrize("regle", ra.REGLES, ids=[r.regle_id for r in ra.REGLES])
def test_systemctl_reste_en_lecture_dans_les_regles(regle):
    import re
    for commande in _commandes_de(regle):
        if "systemctl" in commande:
            assert re.search(r"systemctl is-(active|enabled)", commande)


def test_aucun_geste_ne_touche_sshd_config_ni_un_compose():
    """Deux fichiers que l'application ne modifie jamais : `sshd_config` (on y
    perdrait l'accès) et les `compose.yaml` (ils appartiennent à Dockge et à
    l'utilisateur). La règle `restart_policy` AFFICHE la ligne à ajouter."""
    for geste in ra.GESTES:
        assert "sshd_config" not in geste.commande
        assert "compose.y" not in geste.commande


def test_tous_les_gestes_sont_sensibles():
    """Aucune correction d'audit n'est anodine : toutes passent par
    `confirm_action`."""
    assert all(g.sensible for g in ra.GESTES)


def test_aucun_geste_ne_contient_de_commande_interdite():
    import re
    for geste in ra.GESTES:
        for motif in (r"docker system prune", r"docker volume prune",
                      r"\brm -r\b", r"down -v"):
            assert not re.search(motif, geste.commande), geste.geste_id


def test_la_correction_de_restart_policy_est_un_texte_pas_une_commande():
    """La règle affiche la ligne de compose et ne modifie aucun fichier."""
    assert ra.regle("restart_policy").geste_id == ""
    resultat = _juger("restart_policy",
                      [_sortie("docker inspect", "docker_inspect_restart.txt")])
    assert resultat.correction.strip() == "restart: unless-stopped"


# ============================================================================
#                    2. STRUCTURE ET RÉDACTION
# ============================================================================
def test_les_ids_de_regles_sont_uniques():
    ids = [r.regle_id for r in ra.REGLES]
    assert len(ids) == len(set(ids))


def test_les_ids_de_gestes_sont_uniques():
    ids = [g.geste_id for g in ra.GESTES]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("regle", ra.REGLES, ids=[r.regle_id for r in ra.REGLES])
def test_chaque_regle_explique_pourquoi_ca_compte(regle):
    """Une règle qu'on ne comprend pas est une règle qu'on désactive."""
    assert len(regle.pourquoi) > 200, f"{regle.regle_id} : « pourquoi » trop court"
    assert regle.libelle.strip()
    assert regle.domaine in ra.DOMAINES


@pytest.mark.parametrize("geste", ra.GESTES, ids=[g.geste_id for g in ra.GESTES])
def test_chaque_geste_dit_ce_qu_il_ne_repare_pas(geste):
    assert len(geste.explication) > 150
    assert "NE répare PAS" in geste.explication


def test_chaque_geste_id_reference_un_geste_existant():
    connus = {g.geste_id for g in ra.GESTES}
    for regle in ra.REGLES:
        if regle.geste_id:
            assert regle.geste_id in connus, regle.regle_id


def test_tout_geste_est_propose_par_une_regle():
    proposes = {r.geste_id for r in ra.REGLES if r.geste_id}
    assert {g.geste_id for g in ra.GESTES} == proposes


def test_les_quatre_domaines_portent_des_regles():
    assert ra.domaines_presents() == list(ra.DOMAINES)
    assert sum(len(ra.regles_du_domaine(d)) for d in ra.DOMAINES) == len(ra.REGLES)


def test_les_accesseurs_rendent_none_sur_un_id_inconnu():
    assert ra.regle("nexistepas") is None
    assert ra.geste("nexistepas") is None
    assert ra.regles_du_domaine("nexistepas") == []


def test_une_regle_dont_le_juge_leve_rend_non_applicable():
    """Une règle ne fait jamais tomber la page."""
    cassee = ra.Regle(
        regle_id="cassee", domaine=ra.DOMAINE_DISQUE, libelle="x", pourquoi="y",
        commandes=lambda _c: (_ for _ in ()).throw(RuntimeError("boum")),
        juge=lambda _s, _c: (_ for _ in ()).throw(RuntimeError("boum")),
    )
    assert cassee.construire({}) == []
    assert cassee.evaluer([], {}).verdict == diagnostic.NON_APPLICABLE


# ============================================================================
#           3. RÉSISTANCE AUX REDÉMARRAGES — sur les fixtures
# ============================================================================
def test_restart_policy_repere_les_conteneurs_fragiles():
    """`docker_inspect_restart.txt` : deux conteneurs en `no` sur six."""
    resultat = _juger("restart_policy",
                      [_sortie("docker inspect", "docker_inspect_restart.txt")])
    assert resultat.verdict == diagnostic.PROBLEME
    assert resultat.niveau == "probleme"
    assert "2 conteneur" in resultat.resume
    assert "nextcloud-cron-1" in resultat.detail
    assert "uptime-kuma" in resultat.detail


def test_restart_policy_conforme_quand_tout_est_sur():
    resultat = _juger("restart_policy", [_sortie(
        "docker inspect", texte="/a always\n/b unless-stopped\n")])
    assert resultat.verdict == diagnostic.CONFORME
    assert resultat.niveau == "reussite"


def test_restart_policy_sur_une_commande_en_echec():
    resultat = _juger("restart_policy",
                      [_sortie("docker inspect", texte="", code=1)])
    assert resultat.verdict == diagnostic.NON_APPLICABLE


def test_docker_enabled_detecte_le_demarrage_desactive():
    """`systemctl_is_enabled.txt` : « disabled »."""
    resultat = _juger("docker_enabled",
                      [_sortie("systemctl is-enabled docker", "systemctl_is_enabled.txt")])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "PAS au boot" in resultat.resume
    assert resultat.geste_autorise is True


def test_docker_enabled_ne_se_trompe_pas_sur_le_code_retour():
    """PIÈGE : `systemctl is-enabled` rend le code 1 pour « disabled ».

    Ce n'est pas une erreur, c'est la réponse. Juger sur le code retour ferait
    passer le cas fautif pour un trou d'information, et la règle ne servirait
    à rien du tout.
    """
    resultat = _juger("docker_enabled",
                      [_sortie("systemctl is-enabled docker", texte="disabled\n", code=1)])
    assert resultat.verdict == diagnostic.PROBLEME


def test_docker_enabled_conforme():
    resultat = _juger("docker_enabled",
                      [_sortie("systemctl is-enabled docker", texte="enabled\n")])
    assert resultat.verdict == diagnostic.CONFORME


def test_docker_enabled_sans_reponse():
    resultat = _juger("docker_enabled", [_sortie("systemctl", texte="")])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert resultat.geste_autorise is False


def test_docker_masked_ne_propose_pas_un_geste_qui_echouerait():
    resultat = _juger(
        "docker_enabled",
        [_sortie("systemctl is-enabled docker", texte="masked\n", code=1)],
    )
    assert resultat.verdict == diagnostic.PROBLEME
    assert resultat.geste_autorise is False


def test_stacks_au_boot_repere_la_stack_arretee():
    """`compose_ls.txt` (six projets) contre `find_stacks.txt` (sept dossiers) :
    vaultwarden est déclarée mais ne tourne pas."""
    resultat = _juger("stacks_au_boot", [
        _sortie("docker compose ls", "compose_ls.txt"),
        _sortie("find", "find_stacks.txt"),
    ])
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "1 stack" in resultat.resume
    assert "vaultwarden" in resultat.detail


def test_stacks_au_boot_conforme_quand_tout_tourne():
    resultat = _juger("stacks_au_boot", [
        _sortie("docker compose ls", texte='[{"Name":"npm"}]'),
        _sortie("find", texte="/opt/stacks/npm/compose.yaml\n"),
    ])
    assert resultat.verdict == diagnostic.CONFORME


# ============================================================================
#                   4. HYGIÈNE DU DISQUE — sur les fixtures
# ============================================================================
def test_log_rotation_absente_dans_daemon_json():
    """`daemon_json.txt` : le fichier existe mais ne borne pas les logs."""
    resultat = _juger("log_rotation", [_sortie("cat daemon.json", "daemon_json.txt")])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "aucune rotation" in resultat.resume
    assert resultat.geste_autorise is True


def test_log_rotation_avertit_sur_l_ordre_des_corrections():
    """L'ordre des deux corrections n'est pas indifférent : redémarrer le démon
    coupe les conteneurs sans politique de redémarrage adéquate."""
    resultat = _juger("log_rotation", [_sortie("cat daemon.json", "daemon_json.txt")])
    assert "politique de" in resultat.detail
    assert "RECRÉÉS" in resultat.detail or "recréés" in resultat.detail


def test_log_rotation_conforme():
    resultat = _juger("log_rotation", [_sortie("cat", texte=(
        '{"log-opts":{"max-size":"10m","max-file":"3"}}'))])
    assert resultat.verdict == diagnostic.CONFORME
    assert "10m" in resultat.resume


def test_log_rotation_fichier_absent():
    resultat = _juger("log_rotation",
                      [_sortie("cat", texte=diagnostic.MARQUEUR_ABSENT)])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "n'existe pas" in resultat.resume


def test_log_rotation_fichier_invalide_ne_propose_rien():
    """On ne touche à RIEN quand on n'a pas su lire le fichier."""
    resultat = _juger("log_rotation", [_sortie("cat", texte="{pas du json")])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "AUCUNE correction" in resultat.detail
    assert resultat.geste_autorise is False


def test_logs_volumineux_sur_le_fichier_de_2_4_go():
    """`du_docker_logs.txt` : 2,4 Go et 180 Mo au-delà du seuil de 50 Mo."""
    resultat = _juger("logs_volumineux", [_sortie("du -sh", "du_docker_logs.txt")])
    assert resultat.verdict == diagnostic.PROBLEME     # > 1 Go
    assert "2.4G" in resultat.resume
    assert "2 fichier" in resultat.resume
    assert "-json.log" in resultat.detail
    assert resultat.geste_autorise is True


def test_commande_de_vidage_refuse_un_chemin_injecte():
    geste = ra.geste("vider_log_conteneur")
    with pytest.raises(ValueError, match="chemin de log Docker invalide"):
        ra.commande_geste(
            geste,
            "/var/lib/docker/containers/aa/aa-json.log; touch /tmp/pwned",
        )


def test_commande_de_vidage_accepte_uniquement_le_chemin_docker_attendu():
    geste = ra.geste("vider_log_conteneur")
    identifiant = "a" * 64
    chemin = f"/var/lib/docker/containers/{identifiant}/{identifiant}-json.log"
    assert ra.commande_geste(geste, chemin) == f"sudo truncate -s 0 {chemin}"


def test_logs_volumineux_a_ameliorer_sous_le_giga():
    resultat = _juger("logs_volumineux", [_sortie("du -sh", texte=(
        "300M\t/var/lib/docker/containers/aa/aa-json.log\n"))])
    assert resultat.verdict == diagnostic.A_AMELIORER


def test_logs_volumineux_conforme():
    resultat = _juger("logs_volumineux", [_sortie("du -sh", texte=(
        "4.0K\t/var/lib/docker/containers/aa/aa-json.log\n"))])
    assert resultat.verdict == diagnostic.CONFORME


def test_croissance_disque_premiere_mesure():
    """La seule règle qui ne peut rien dire la première fois qu'on la lance."""
    resultat = _juger("croissance_disque", [_sortie("df -h", "df_plein.txt")])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert "première mesure" in resultat.resume


def test_croissance_disque_affiche_la_tendance():
    """`df.txt` (50 %) puis `df_plein.txt` (96 %) : +46 points sur « / »."""
    resultat = _juger(
        "croissance_disque", [_sortie("df -h", "df_plein.txt")],
        occupation_precedente={"/": 50, "/boot": 13, "/srv": 88},
        date_occupation_lisible="12/07/2026",
    )
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "46 points" in resultat.resume
    assert "12/07/2026" in resultat.resume
    assert "50 % → 96 %" in resultat.detail


def test_croissance_disque_stable_est_conforme():
    resultat = _juger(
        "croissance_disque", [_sortie("df -h", "df_plein.txt")],
        occupation_precedente={"/": 95, "/boot": 13, "/srv": 88},
    )
    assert resultat.verdict == diagnostic.CONFORME


# ------------------------------------------ taille des services (brique 71)
_DU = [_sortie("du -sb", "du_stacks.txt")]
_GO = 1024 ** 3


def test_taille_des_services_sans_seuil_informe_sans_juger():
    """Sans seuil déclaré, la règle est un classement, pas un verdict."""
    resultat = _juger("taille_des_services", _DU)
    assert resultat.verdict == diagnostic.CONFORME
    assert "7 services" in resultat.resume
    assert "wordpress" in resultat.detail
    assert "première mesure" in resultat.resume


def test_taille_des_services_signale_un_depassement():
    resultat = _juger("taille_des_services", _DU, seuils={"wordpress": 20 * _GO})
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "wordpress" in resultat.resume
    assert "seuil 20,0 Go" in resultat.detail


def test_taille_des_services_nomme_tous_les_depassements():
    resultat = _juger("taille_des_services", _DU,
                      seuils={"wordpress": 20 * _GO, "nextcloud": 1 * _GO})
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "wordpress" in resultat.resume and "nextcloud" in resultat.resume


def test_taille_des_services_sous_le_seuil_est_conforme():
    resultat = _juger("taille_des_services", _DU, seuils={"wordpress": 500 * _GO})
    assert resultat.verdict == diagnostic.CONFORME


def test_taille_des_services_affiche_la_tendance():
    """Le second audit dit qui GROSSIT, pas seulement qui est gros."""
    resultat = _juger(
        "taille_des_services", _DU,
        tailles_precedentes={"wordpress": 20696061952, "nextcloud": 18253611008},
        date_tailles_lisible="12/07/2026",
    )
    assert resultat.verdict == diagnostic.CONFORME
    assert "+3,7 Go" in resultat.detail
    assert "12/07/2026" in resultat.detail
    assert "inchangé" in resultat.detail          # nextcloud n'a pas bougé
    assert "première mesure" not in resultat.resume


def test_taille_des_services_juge_sur_les_lignes_pas_sur_le_code_retour():
    """`du` sort en 1 sur un dossier refusé (audit sans sudo) — sans avoir menti."""
    sortie = _sortie("du -sb", texte="2048\t/opt/stacks/npm\n", code=1)
    resultat = _juger("taille_des_services", [sortie])
    assert resultat.verdict == diagnostic.CONFORME
    assert "npm" in resultat.detail


def test_taille_des_services_sans_rien_a_lire_est_indetermine():
    """Un audit qui n'a pas pu lire ne crie pas « problème »."""
    resultat = _juger("taille_des_services", [_sortie("du -sb", texte="", code=1)])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert _juger("taille_des_services", []).verdict == diagnostic.NON_APPLICABLE


def test_journal_systemd_non_borne():
    """`journalctl_disk_usage.txt` (3,8 Go) + `journald_conf.txt` (tout commenté)."""
    resultat = _juger("journal_systemd", [
        _sortie("journalctl --disk-usage", "journalctl_disk_usage.txt"),
        _sortie("cat journald.conf", "journald_conf.txt"),
    ])
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "3,8 Go" in resultat.resume
    assert "SystemMaxUse" in resultat.detail


def test_journal_systemd_borne_est_conforme():
    resultat = _juger("journal_systemd", [
        _sortie("journalctl --disk-usage", "journalctl_disk_usage.txt"),
        _sortie("cat", texte="SystemMaxUse=500M\n"),
    ])
    assert resultat.verdict == diagnostic.CONFORME
    assert "borné" in resultat.resume


def test_journal_systemd_ignore_une_ligne_commentee():
    """`#SystemMaxUse=` est la valeur par DÉFAUT commentée, pas un réglage."""
    resultat = _juger("journal_systemd", [
        _sortie("journalctl --disk-usage", "journalctl_disk_usage.txt"),
        _sortie("cat", texte="#SystemMaxUse=500M\n"),
    ])
    assert resultat.verdict == diagnostic.A_AMELIORER


def test_journal_systemd_petit_est_conforme():
    resultat = _juger("journal_systemd", [
        _sortie("journalctl", texte="Archived and active journals take up 120M "
                                    "in the file system.\n"),
        _sortie("cat", texte="#SystemMaxUse=\n"),
    ])
    assert resultat.verdict == diagnostic.CONFORME


# ============================================================================
#              5. CERTIFICATS ET EXPOSITION — sur les fixtures
# ============================================================================
def test_certificats_sans_domaine_est_non_applicable():
    """Jamais une erreur : il n'y a aucune découverte automatique (pas d'API NPM)."""
    resultat = _juger("certificats", [])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert resultat.niveau == "info"
    assert "aucun domaine" in resultat.resume


def test_certificats_sans_domaine_ne_demande_aucune_commande():
    assert ra.regle("certificats").construire(ra.contexte()) == []


def test_une_commande_par_domaine_declare():
    contexte = ra.contexte(domaines=["a.exemple.fr", "b.exemple.fr"])
    commandes = ra.regle("certificats").construire(contexte)
    assert len(commandes) == 2
    assert "a.exemple.fr" in commandes[0]
    assert "openssl s_client" in commandes[0]


def test_certificat_proche_de_l_echeance():
    """`openssl_enddate.txt` expire le 30/07/2026 : 4 jours au 26/07."""
    resultat = _juger("certificats",
                      [_sortie("openssl", "openssl_enddate.txt")],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "4 jour(s) restants" in resultat.detail


def test_certificat_deja_expire():
    """`openssl_enddate_expire.txt` : expiré depuis le 03/04/2026."""
    resultat = _juger("certificats",
                      [_sortie("openssl", "openssl_enddate_expire.txt")],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "EXPIRÉ depuis 114 jour(s)" in resultat.detail


def test_certificat_confortable_est_conforme():
    resultat = _juger("certificats",
                      [_sortie("openssl", texte="notAfter=Oct 30 08:15:00 2026 GMT")],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.CONFORME


def test_certificat_dans_la_zone_d_avertissement():
    resultat = _juger("certificats",
                      [_sortie("openssl", texte="notAfter=Aug 10 08:15:00 2026 GMT")],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.A_AMELIORER


def test_le_pire_certificat_decide_du_verdict():
    resultat = _juger("certificats", [
        _sortie("openssl", texte="notAfter=Oct 30 08:15:00 2026 GMT"),
        _sortie("openssl", "openssl_enddate.txt"),
    ], domaines=["bon.exemple.fr", "urgent.exemple.fr"])
    assert resultat.verdict == diagnostic.PROBLEME


def test_domaine_injoignable_n_est_pas_une_erreur():
    resultat = _juger("certificats",
                      [_sortie("openssl", texte="connect: Connection refused", code=1)],
                      domaines=["absent.exemple.fr"])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert "injoignable" in resultat.detail


# --- Accessibilité des services publiés (la règle « conteneur vert, site 502 »)
def _http(code: int, exit_curl: int = 0, temps: float = 0.1) -> ra.Sortie:
    return ra.Sortie(commande="curl",
                     stdout=f"HTTP {code:03d} TEMPS {temps} EXIT {exit_curl}", code=0)


def test_accessibilite_sans_domaine_est_non_applicable():
    resultat = _juger("accessibilite_services", [])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert "aucun domaine" in resultat.resume


def test_accessibilite_une_commande_curl_par_domaine():
    contexte = ra.contexte(domaines=["a.exemple.fr", "b.exemple.fr"])
    commandes = ra.regle("accessibilite_services").construire(contexte)
    assert len(commandes) == 2
    assert commandes[0].startswith("curl -s -o /dev/null")
    assert "a.exemple.fr" in commandes[0]


def test_accessibilite_service_qui_repond_est_conforme():
    resultat = _juger("accessibilite_services", [_http(200)],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.CONFORME
    assert "répond (200)" in resultat.detail


def test_accessibilite_502_derriere_un_certificat_valide_est_un_probleme():
    """Le cas central : le proxy répond, l'application derrière est en panne."""
    resultat = _juger("accessibilite_services", [_http(502)],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "502" in resultat.detail
    assert "l'application non" in resultat.detail


def test_accessibilite_injoignable_ne_crie_pas_au_loup():
    """Injoignable DEPUIS LE SERVEUR (hairpin absent, délai) → non applicable,
    jamais « problème » : le service peut marcher pour les visiteurs."""
    resultat = _juger("accessibilite_services", [_http(0, exit_curl=28)],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert "injoignable depuis le serveur" in resultat.detail
    assert "hairpin" in resultat.detail


def test_accessibilite_un_service_ok_couvre_un_autre_injoignable():
    """Mélange conforme + injoignable : le verdict global reste conforme,
    l'injoignable est signalé sans faire basculer la règle."""
    resultat = _juger("accessibilite_services", [_http(200), _http(0, exit_curl=7)],
                      domaines=["ok.exemple.fr", "hairpin.exemple.fr"])
    assert resultat.verdict == diagnostic.CONFORME
    assert "injoignable depuis le serveur" in resultat.detail


def test_accessibilite_service_protege_par_auth_reste_conforme():
    resultat = _juger("accessibilite_services", [_http(403)],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.CONFORME
    assert "authentification" in resultat.detail


def test_accessibilite_404_a_la_racine_est_a_ameliorer():
    resultat = _juger("accessibilite_services", [_http(404)],
                      domaines=["api.exemple.fr"])
    assert resultat.verdict == diagnostic.A_AMELIORER


def test_accessibilite_le_pire_service_decide_du_verdict():
    resultat = _juger("accessibilite_services", [_http(200), _http(502)],
                      domaines=["bon.exemple.fr", "casse.exemple.fr"])
    assert resultat.verdict == diagnostic.PROBLEME


def test_accessibilite_commande_en_echec_est_indeterminee():
    """curl absent / pas de fixture : jamais « problème »."""
    resultat = _juger("accessibilite_services",
                      [ra.Sortie(commande="curl", stdout="", code=127)],
                      domaines=["cloud.exemple.fr"])
    assert resultat.verdict == diagnostic.NON_APPLICABLE
    assert "impossible" in resultat.detail


def test_ports_exposes_repere_la_regle_orpheline():
    """`ufw_status_numbered.txt` ouvre 9443, que `docker_ps_ports.txt` ne publie pas."""
    resultat = _juger("ports_exposes", [
        _sortie("docker ps", "docker_ps_ports.txt"),
        _sortie("ufw status", "ufw_status_numbered.txt"),
    ])
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "9443" in resultat.detail
    # 80 et 443 sont publiés : le reverse proxy est en place, donc les services
    # publiés en direct sont signalés eux aussi.
    assert "5001" in resultat.detail


def test_ports_exposes_conforme():
    resultat = _juger("ports_exposes", [
        _sortie("docker ps", texte="0.0.0.0:80->80/tcp\n0.0.0.0:443->443/tcp\n"),
        _sortie("ufw", texte="[ 1] 80/tcp   ALLOW IN  Anywhere\n"
                             "[ 2] 443/tcp  ALLOW IN  Anywhere\n"),
    ])
    assert resultat.verdict == diagnostic.CONFORME


def test_ports_exposes_ne_passe_pas_au_vert_si_ufw_est_inactif():
    resultat = _juger("ports_exposes", [
        _sortie("docker ps", texte="0.0.0.0:80->80/tcp\n0.0.0.0:443->443/tcp\n"),
        _sortie("ufw", texte="Status: inactive\n"),
    ])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "inactif" in resultat.resume


def test_ssh_durci_signale_root_et_mot_de_passe():
    """`sshd_config.txt` : `PermitRootLogin yes` et `PasswordAuthentication yes`."""
    resultat = _juger("ssh_durci", [_sortie("grep", "sshd_config.txt")])
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "root" in resultat.resume
    assert "mot de passe" in resultat.resume


def test_ssh_durci_renvoie_vers_le_parcours_et_n_a_aucun_geste():
    """Modifier `sshd_config` depuis l'appli = perdre l'accès. Lecture seule."""
    assert ra.regle("ssh_durci").geste_id == ""
    resultat = _juger("ssh_durci", [_sortie("grep", "sshd_config.txt")])
    assert "Base saine" in resultat.detail
    assert "LECTURE SEULE" in resultat.detail


def test_ssh_durci_conforme():
    resultat = _juger("ssh_durci", [_sortie("grep", texte=(
        "Port 22\nPermitRootLogin no\nPasswordAuthentication no\n"))])
    assert resultat.verdict == diagnostic.CONFORME


def test_ssh_durci_signale_le_defaut_implicite():
    """`PasswordAuthentication` non déclaré vaut « yes » chez OpenSSH."""
    resultat = _juger("ssh_durci", [_sortie("grep", texte="PermitRootLogin no\n")])
    assert resultat.verdict == diagnostic.A_AMELIORER


# ---------------------------------------------------- porte de secours (66)
_SSHD_MDP_COUPE = "Port 22\nPermitRootLogin no\nPasswordAuthentication no\n"


def _empreintes_du_fixture_authorized_keys() -> dict:
    from core import cles_ssh
    cles = cles_ssh.parser_authorized_keys(lire_fixture("authorized_keys.txt"))
    return {c.empreinte: "/chemin/local" for c in cles if c.reconnue}


def test_porte_de_secours_partage_le_grep_de_ssh_durci_mot_pour_mot():
    grep_secours = ra.regle("porte_de_secours").construire({})[1]
    grep_durci = ra.regle("ssh_durci").construire({})[0]
    assert grep_secours == grep_durci == ra.CMD_GREP_SSHD


def test_grep_sshd_tolere_l_absence_de_fichiers_drop_in():
    assert "test -f" in ra.CMD_GREP_SSHD
    assert "done; true" in ra.CMD_GREP_SSHD


def test_porte_de_secours_conforme_si_mot_de_passe_encore_actif():
    """`sshd_config.txt` porte `PasswordAuthentication yes` : au moins une porte."""
    resultat = _juger(
        "porte_de_secours",
        [_sortie("cat", "authorized_keys.txt"), _sortie("grep", "sshd_config.txt")],
        empreintes_locales={},
    )
    assert resultat.verdict == diagnostic.CONFORME
    assert "mot de passe" in resultat.detail.lower()


def test_porte_de_secours_conforme_si_une_cle_est_inconnue_de_ce_pc():
    resultat = _juger(
        "porte_de_secours",
        [_sortie("cat", "authorized_keys.txt"), _sortie("grep", texte=_SSHD_MDP_COUPE)],
        empreintes_locales={},
    )
    assert resultat.verdict == diagnostic.CONFORME


def test_porte_de_secours_a_ameliorer_si_tout_tient_sur_ce_pc():
    """Mot de passe coupé ET les trois clés autorisées connues de ce PC."""
    resultat = _juger(
        "porte_de_secours",
        [_sortie("cat", "authorized_keys.txt"), _sortie("grep", texte=_SSHD_MDP_COUPE)],
        empreintes_locales=_empreintes_du_fixture_authorized_keys(),
    )
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "tient sur ce PC" in resultat.resume
    # Le détail nomme les fichiers de clé que ce PC détient (critère d'accept.).
    assert "/chemin/local" in resultat.detail


def test_porte_de_secours_indetermine_si_une_lecture_echoue():
    for sorties in (
        [_sortie("cat", code=1), _sortie("grep", "sshd_config.txt")],
        [_sortie("cat", "authorized_keys.txt"), _sortie("grep", code=2)],
        [_sortie("cat", "authorized_keys.txt")],
    ):
        resultat = _juger("porte_de_secours", sorties, empreintes_locales={})
        assert resultat.verdict == diagnostic.NON_APPLICABLE


def test_porte_de_secours_liste_les_inconnues_sans_les_qualifier():
    resultat = _juger(
        "porte_de_secours",
        [_sortie("cat", "authorized_keys.txt"), _sortie("grep", texte=_SSHD_MDP_COUPE)],
        empreintes_locales={},
    )
    # Les clés inconnues sont NOMMÉES mais jamais dites « porte de secours ».
    assert "yannis@pc-bureau" in resultat.detail
    assert "vieille clé oubliée" in resultat.detail
    assert "porte de secours à soi" not in resultat.detail


def test_porte_de_secours_n_a_aucun_geste():
    assert ra.regle("porte_de_secours").geste_id == ""


# ============================================================================
#            6. SAUVEGARDES ET MISES À JOUR — sur les fixtures
# ============================================================================
def _sources():
    return [
        SourceSauvegarde(id="nextcloud", libelle="Nextcloud"),
        SourceSauvegarde(id="configuration", libelle="Configuration du serveur"),
    ]


def test_sauvegardes_recentes_sans_source_declaree():
    resultat = _juger("sauvegardes_recentes", [_sortie("find", "find_backups.txt")])
    assert resultat.verdict == diagnostic.NON_APPLICABLE


def test_sauvegardes_recentes_detaille_par_source():
    """`find_backups.txt` : archives du 18/07/2026 — 8 jours au 26/07."""
    resultat = _juger("sauvegardes_recentes",
                      [_sortie("find", "find_backups.txt")],
                      sources=_sources())
    assert "Nextcloud" in resultat.detail
    assert "Configuration du serveur" in resultat.detail
    assert resultat.verdict in (diagnostic.A_AMELIORER, diagnostic.PROBLEME)


def test_sauvegardes_recentes_signale_une_source_sans_archive():
    """C'est toujours UNE source qui est oubliée, pas toutes."""
    sources = _sources() + [SourceSauvegarde(id="vaultwarden", libelle="Vaultwarden")]
    resultat = _juger("sauvegardes_recentes",
                      [_sortie("find", "find_backups.txt")],
                      sources=sources)
    assert resultat.verdict == diagnostic.PROBLEME
    assert "Vaultwarden : AUCUNE archive" in resultat.detail


def test_sauvegardes_recentes_conforme_quand_tout_est_frais():
    recent = MAINTENANT.timestamp() - 3600
    listing = f"{recent}|1024|/srv/backups/nextcloud/nextcloud_20260726-030000.gsbackup\n"
    resultat = _juger("sauvegardes_recentes", [_sortie("find", texte=listing)],
                      sources=[SourceSauvegarde(id="nextcloud", libelle="Nextcloud")])
    assert resultat.verdict == diagnostic.CONFORME


def test_sauvegardes_recentes_reconnait_le_paquet_unique():
    """Briques 73/74 (11/09/2026) : chaque source écrit désormais UN SEUL
    `.gsbackup` (archive + dump + manifeste + empreintes, plus de fichiers
    séparés). La règle ne doit pas se fier à une extension particulière —
    seul le sous-dossier (id de la source) compte."""
    recent = MAINTENANT.timestamp() - 3600
    listing = f"{recent}|1024|/srv/backups/nextcloud/nextcloud_20260726-020000.gsbackup\n"
    resultat = _juger("sauvegardes_recentes", [_sortie("find", texte=listing)],
                      sources=[SourceSauvegarde(id="nextcloud", libelle="Nextcloud")])
    assert resultat.verdict == diagnostic.CONFORME


def test_sauvegardes_recentes_ne_confond_pas_deux_ids_proches():
    recent = MAINTENANT.timestamp() - 3600
    listing = f"{recent}|1024|/srv/backups/myapp/myapp_20260726.gsbackup\n"
    resultat = _juger(
        "sauvegardes_recentes",
        [_sortie("find", texte=listing)],
        sources=[SourceSauvegarde(id="app", libelle="App")],
    )
    assert resultat.verdict == diagnostic.PROBLEME
    assert "AUCUNE archive" in resultat.detail


def _ligne_ps(nom: str) -> str:
    return nom


def test_couverture_sauvegardes_sortie_manquante_indetermine():
    resultat = _juger("couverture_sauvegardes", [_sortie("docker ps", texte="", code=1)])
    assert resultat.verdict == diagnostic.NON_APPLICABLE


def test_couverture_sauvegardes_rien_de_connu_installe():
    resultat = _juger("couverture_sauvegardes", [_sortie("docker ps", texte=_ligne_ps("watchtower"))])
    assert resultat.verdict == diagnostic.NON_APPLICABLE


def test_couverture_sauvegardes_manque_signale():
    """Dockge tourne, aucune source « dockge » déclarée : manque, texte seul,
    aucun bouton (choix de Yannis — voir `regles_audit.py`)."""
    resultat = _juger("couverture_sauvegardes", [_sortie("docker ps", texte=_ligne_ps("dockge"))])
    assert resultat.verdict == diagnostic.PROBLEME
    assert "Dockge" in resultat.detail
    assert "Mes applications" in resultat.detail
    regle = ra.regle("couverture_sauvegardes")
    assert regle.geste_id == ""


def test_couverture_sauvegardes_conforme_quand_declaree():
    resultat = _juger(
        "couverture_sauvegardes",
        [_sortie("docker ps", texte=_ligne_ps("dockge"))],
        sources=[SourceSauvegarde(id="dockge", libelle="Dockge")],
    )
    assert resultat.verdict == diagnostic.CONFORME


# --------------------------------------- sources orphelines (brique 65)
_ORPHELINE = SourceSauvegarde(
    id="jellyfin", libelle="Jellyfin", archive=ArchiveSpec(conteneur="jellyfin"),
)


def test_couverture_sauvegardes_orpheline_seule_est_a_ameliorer():
    """Rien n'est en danger (aucune donnée non sauvegardée), mais la sauvegarde
    échoue chaque nuit et « sauvegardes récentes » restera rouge sans jamais
    pouvoir être satisfaite : c'est à corriger, pas à ignorer."""
    resultat = _juger(
        "couverture_sauvegardes",
        [_sortie("docker ps", texte=_ligne_ps("dockge"))],
        sources=[SourceSauvegarde(id="dockge", libelle="Dockge"), _ORPHELINE],
    )
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "Jellyfin" in resultat.detail
    assert "Mes applications" in resultat.detail


def test_couverture_sauvegardes_manque_reste_prioritaire_sur_orpheline():
    """Des données non sauvegardées passent avant une sauvegarde inutile : le
    verdict reste PROBLEME, et l'orpheline s'ajoute au détail."""
    resultat = _juger(
        "couverture_sauvegardes",
        [_sortie("docker ps", texte=_ligne_ps("dockge"))],
        sources=[_ORPHELINE],
    )
    assert resultat.verdict == diagnostic.PROBLEME
    assert "Dockge" in resultat.detail       # le manque
    assert "Jellyfin" in resultat.detail     # l'orpheline


def test_couverture_sauvegardes_source_dont_le_conteneur_tourne_nest_pas_orpheline():
    lignes = "\n".join([_ligne_ps("dockge"), _ligne_ps("jellyfin")])
    sortie = _sortie("docker ps", texte=lignes)
    resultat = _juger(
        "couverture_sauvegardes", [sortie],
        sources=[SourceSauvegarde(id="dockge", libelle="Dockge"), _ORPHELINE],
    )
    assert resultat.verdict == diagnostic.CONFORME
    assert "Jellyfin" not in (resultat.detail or "")


def test_restauration_testee_jamais_faite():
    """Une sauvegarde jamais testée n'est qu'une intention."""
    resultat = _juger("restauration_testee", [])
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "aucun test" in resultat.resume
    assert "intention" in resultat.detail


def test_restauration_testee_recente_est_conforme():
    resultat = _juger("restauration_testee", [],
                      dernier_test_restauration=datetime(2026, 6, 1))
    assert resultat.verdict == diagnostic.CONFORME
    assert "01/06/2026" in resultat.resume


def test_restauration_testee_trop_ancienne():
    resultat = _juger("restauration_testee", [],
                      dernier_test_restauration=datetime(2025, 6, 1))
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "6 mois" in resultat.detail


def test_restauration_testee_ne_demande_rien_au_serveur():
    """Elle lit l'historique local (brique 24), pas le serveur."""
    assert ra.regle("restauration_testee").construire(ra.contexte()) == []


def test_images_a_jour_sans_detection():
    resultat = _juger("images_a_jour", [])
    assert resultat.verdict == diagnostic.NON_APPLICABLE


def test_images_a_jour_conforme():
    resultat = _juger("images_a_jour", [], maj_disponibles=0)
    assert resultat.verdict == diagnostic.CONFORME


def test_images_a_jour_avec_des_mises_a_jour():
    resultat = _juger("images_a_jour", [], maj_disponibles=3)
    assert resultat.verdict == diagnostic.A_AMELIORER
    assert "3 image" in resultat.resume


def test_le_libelle_de_mise_a_jour_est_bien_celui_de_la_brique_05():
    """Garde-fou sur une valeur recopiée entre deux modules.

    La page comptait les images en retard en comparant à « maj » alors que
    `compare_digests` rend « maj_dispo » : le décompte était SILENCIEUSEMENT
    toujours nul, et la règle affichait « toutes les images sont à jour » sans
    rien avoir vérifié. Une règle verte qui ne vérifie rien est pire que pas de
    règle du tout — d'où ce test.
    """
    from core.updates import compare_digests
    from modules.audit import STATUT_MAJ_DISPONIBLE

    en_retard = compare_digests("repo@sha256:local", "sha256:distant")
    assert en_retard == STATUT_MAJ_DISPONIBLE
    assert compare_digests("repo@sha256:memechose", "sha256:memechose") == "a_jour"
    assert compare_digests("", "sha256:distant") == "inconnu"


def test_prepasse_maj_partielle_ne_conclut_pas_zero_mise_a_jour():
    from modules.audit import AuditPage

    class _Prepasse:
        _maj_images = ["image:latest"]
        _maj_index = 1
        _maj_compte = 0
        _maj_verifiees = 0
        _contexte = {}

        def _suivante(self):
            self.terminee = True

    prepasse = _Prepasse()
    AuditPage._maj_suivante(prepasse)
    assert prepasse._maj_disponibles is None
    assert prepasse._contexte["maj_disponibles"] is None
    assert prepasse.terminee is True


def test_prepasse_maj_complete_peut_conclure_zero_mise_a_jour():
    from modules.audit import AuditPage

    class _Prepasse:
        _maj_images = ["image:latest"]
        _maj_index = 1
        _maj_compte = 0
        _maj_verifiees = 1
        _contexte = {}

        def _suivante(self):
            pass

    prepasse = _Prepasse()
    AuditPage._maj_suivante(prepasse)
    assert prepasse._maj_disponibles == 0


# ============================================================================
#                7. SYNTHÈSE ET DONNÉES LOCALES DU PROFIL
# ============================================================================
def test_la_synthese_compte_sans_noter():
    """Pas de note sur 100 : pondérer treize règles hétérogènes serait arbitraire."""
    verdicts = [diagnostic.CONFORME] * 9 + [diagnostic.A_AMELIORER] * 3 \
        + [diagnostic.PROBLEME]
    assert diagnostic.texte_synthese_audit(verdicts) == (
        "9 règles conformes, 3 à améliorer, 1 problème"
    )
    assert diagnostic.niveau_synthese_audit(verdicts) == "probleme"


def test_les_verdicts_retombent_sur_les_trois_couleurs_de_la_brique_24():
    couleurs = {ra.ResultatRegle(v).niveau for v in diagnostic.VERDICTS_AUDIT}
    assert couleurs == {"info", "reussite", "probleme"}


def test_contexte_lit_la_configuration():
    class _Config:
        def get(self, cle, defaut=None):
            return {"backup_dir": "/mnt/backup", "stacks_dir": "/srv/stacks",
                    "backup_warn_days": 3}.get(cle, defaut)

    ctx = ra.contexte(_Config())
    assert ctx["backup_dir"] == "/mnt/backup"
    assert ctx["stacks_dir"] == "/srv/stacks"
    assert ctx["backup_warn_days"] == 3


def test_contexte_a_des_defauts_sans_configuration():
    ctx = ra.contexte(None)
    assert ctx["backup_dir"] == "/srv/backups"
    assert ctx["stacks_dir"] == "/opt/stacks"
    assert ctx["backup_warn_days"] == 7


def test_contexte_suit_le_disque_externe_de_destination():
    """`backup_dir` seul mentirait sur un profil dont la destination (brique 10)
    est un disque externe : l'audit chercherait des archives dans un dossier
    que plus personne n'écrit depuis le basculement."""
    class _Config:
        def get(self, cle, defaut=None):
            return {
                "backup_dir": "/srv/backups",
                "backup_target": "disque_externe",
                "backup_target_chiffre": True,
                "backup_target_source": "",
                "crypt_mapper": "sauvegardes",
                "crypt_mount": "/mnt/sauvegardes",
            }.get(cle, defaut)

    ctx = ra.contexte(_Config())
    assert ctx["backup_dir"] == "/mnt/sauvegardes"


def test_les_jetons_de_chemin_sont_substitues():
    contexte = ra.contexte(domaines=[])
    for regle in ra.REGLES:
        for commande in regle.construire(contexte):
            assert "__" not in substituer_jetons(commande, ra.jetons(contexte)), \
                regle.regle_id


def test_les_jetons_de_chemin_sont_echappes_pour_le_shell():
    contexte = ra.contexte()
    contexte["stacks_dir"] = "/srv/stacks clients; touch /tmp/pwned"
    valeurs = ra.jetons(contexte)
    assert valeurs[ra.JETON_STACKS] == shlex.quote(contexte["stacks_dir"])
    commande = substituer_jetons(
        f"find {ra.JETON_STACKS} -maxdepth 2",
        valeurs,
    )
    assert commande == "find '/srv/stacks clients; touch /tmp/pwned' -maxdepth 2"


# ---------------------------------------------------- données locales (32 §1)
def test_normalisation_des_domaines():
    """L'utilisateur colle presque toujours une URL complète."""
    assert audit_local.normaliser_domaine("https://cloud.exemple.fr/apps/files") \
        == "cloud.exemple.fr"
    assert audit_local.normaliser_domaine("  CLOUD.Exemple.FR  ") == "cloud.exemple.fr"
    assert audit_local.normaliser_domaine("cloud.exemple.fr:443") == "cloud.exemple.fr"


def test_domaines_invalides_refuses():
    for brut in ("", "   ", "pas de point", "http://", "exemple", "a b.fr",
                 "cloud_exemple.fr"):
        assert audit_local.normaliser_domaine(brut) == ""


def test_ajout_et_retrait_de_domaine():
    etat = audit_local.EtatAudit()
    assert audit_local.ajouter_domaine(etat, "https://cloud.exemple.fr/") is True
    assert etat.domaines == ["cloud.exemple.fr"]
    assert audit_local.ajouter_domaine(etat, "cloud.exemple.fr") is False   # doublon
    assert audit_local.ajouter_domaine(etat, "n'importe quoi") is False
    assert audit_local.retirer_domaine(etat, "CLOUD.exemple.fr") is True
    assert etat.domaines == []
    assert audit_local.retirer_domaine(etat, "cloud.exemple.fr") is False


def test_memorisation_de_l_occupation():
    lignes = diagnostic.parse_df(lire_fixture("df_plein.txt"))
    etat = audit_local.EtatAudit()
    audit_local.memoriser_occupation(etat, lignes, MAINTENANT)
    assert etat.occupation == {"/": 96, "/boot": 13, "/srv": 88}
    assert audit_local.date_lisible(etat.date_occupation) == "26/07/2026"


def test_aller_retour_sur_disque(tmp_path):
    """Les données locales passent par `ecrire_json` (brique 18), pas `open()`."""
    chemin = str(tmp_path / "audit.json")
    etat = audit_local.EtatAudit(domaines=["cloud.exemple.fr"],
                                 occupation={"/": 96},
                                 date_occupation="2026-07-26T10:00:00")
    audit_local.enregistrer(chemin, etat)
    relu = audit_local.charger(chemin)
    assert relu.domaines == ["cloud.exemple.fr"]
    assert relu.occupation == {"/": 96}
    assert relu.date_occupation == "2026-07-26T10:00:00"


def test_chargement_tolere_un_fichier_absent_ou_corrompu(tmp_path):
    assert audit_local.charger(str(tmp_path / "absent.json")).domaines == []
    casse = tmp_path / "casse.json"
    casse.write_text("pas du json", encoding="utf-8")
    assert audit_local.charger(str(casse)).domaines == []


def test_le_chemin_suit_le_profil_actif(tmp_path):
    class _Config:
        def chemin_donnees_profil(self):
            return str(tmp_path)

    assert audit_local.audit_json_path(_Config()) == str(tmp_path / "audit.json")


def test_date_lisible_tolere_un_horodatage_casse():
    assert audit_local.date_lisible("") == ""
    assert audit_local.date_lisible("n'importe quoi") == ""


# ------------------------------------------ taille des services (brique 71)
def test_memorisation_des_tailles():
    mesures = diagnostic.parse_du_octets(lire_fixture("du_stacks.txt"), "/opt/stacks")
    etat = audit_local.EtatAudit()
    audit_local.memoriser_tailles(etat, mesures, MAINTENANT)
    assert etat.tailles["wordpress"] == 24696061952
    assert "stacks" not in etat.tailles          # la racine n'est pas un service
    assert audit_local.date_lisible(etat.date_tailles) == "26/07/2026"


def test_pose_et_retrait_d_un_seuil():
    etat = audit_local.EtatAudit()
    assert audit_local.definir_seuil(etat, "wordpress", 20 * 1024 ** 3) is True
    assert etat.seuils == {"wordpress": 20 * 1024 ** 3}
    # Un seuil nul ou négatif n'est pas un seuil : c'est un retrait, et
    # l'enregistrer se relirait « 0 octet autorisé » au prochain audit.
    assert audit_local.definir_seuil(etat, "wordpress", 0) is False
    assert audit_local.definir_seuil(etat, "", 10) is False
    assert etat.seuils == {"wordpress": 20 * 1024 ** 3}
    assert audit_local.retirer_seuil(etat, "wordpress") is True
    assert audit_local.retirer_seuil(etat, "wordpress") is False


def test_aller_retour_des_tailles_et_des_seuils(tmp_path):
    chemin = str(tmp_path / "audit.json")
    etat = audit_local.EtatAudit(tailles={"wordpress": 42},
                                 date_tailles="2026-07-26T10:00:00",
                                 seuils={"wordpress": 100})
    audit_local.enregistrer(chemin, etat)
    relu = audit_local.charger(chemin)
    assert relu.tailles == {"wordpress": 42}
    assert relu.date_tailles == "2026-07-26T10:00:00"
    assert relu.seuils == {"wordpress": 100}


def test_les_valeurs_illisibles_du_fichier_sont_ignorees(tmp_path):
    """Un fichier bricolé à la main ne doit pas faire tomber la page."""
    chemin = tmp_path / "audit.json"
    chemin.write_text(
        '{"tailles": {"a": "gros", "b": 12}, "seuils": "pas un dict"}',
        encoding="utf-8",
    )
    relu = audit_local.charger(str(chemin))
    assert relu.tailles == {"b": 12}
    assert relu.seuils == {}


# ============================================================================
#                8. COMPLÉTUDE DU MODE SIMULATION
# ============================================================================
# Comme pour la brique 31 : on vérifie que chaque commande tombe sur la fixture
# qu'on CROIT, pas seulement qu'elle en trouve une. La table se lit de haut en
# bas, première regex gagnante.
_FIXTURE_ATTENDUE = {
    "restart_policy": ["docker_inspect_restart.txt"],
    "docker_enabled": ["systemctl_is_enabled.txt"],
    "stacks_au_boot": ["compose_ls.txt", "find_stacks.txt"],
    "log_rotation": ["daemon_json.txt"],
    "logs_volumineux": ["du_docker_logs.txt"],
    "croissance_disque": ["df_plein.txt"],
    "journal_systemd": ["journalctl_disk_usage.txt", "journald_conf.txt"],
    "disques_sains": ["smart_etat.txt"],
    "certificats": ["openssl_enddate.txt"],
    "accessibilite_services": ["curl_http_status.txt"],
    "ports_exposes": ["docker_ps_ports.txt", "ufw_status_numbered.txt"],
    "ssh_durci": ["sshd_config.txt"],
    "porte_de_secours": ["authorized_keys.txt", "sshd_config.txt"],
    "sauvegardes_recentes": ["find_backups.txt", "coffre_etat.txt"],
    "couverture_sauvegardes": ["docker_ps_noms.txt"],
    "restauration_testee": [],
    "images_a_jour": [],
    "taille_des_services": ["du_stacks.txt"],
}


def _premiere_entree(commande: str):
    import re
    for motif, spec, _code in FIXTURES:
        if re.search(motif, commande):
            return spec
    return None


def test_chaque_commande_de_regle_tombe_sur_la_bonne_fixture():
    contexte = ra.contexte(domaines=["cloud.exemple.fr"], maintenant=MAINTENANT)
    for regle in ra.REGLES:
        attendues = _FIXTURE_ATTENDUE[regle.regle_id]
        commandes = [substituer_jetons(c, ra.jetons(contexte))
                     for c in regle.construire(contexte)]
        assert len(commandes) == len(attendues), (
            f"{regle.regle_id} : {len(commandes)} commande(s) pour "
            f"{len(attendues)} fixture(s) attendue(s)"
        )
        for commande, nom in zip(commandes, attendues):
            spec = _premiere_entree(commande)
            assert spec is not None, (
                f"{regle.regle_id} n'a aucune réponse en simulation : « {commande} »"
            )
            assert spec == f"fichier:{nom}", (
                f"{regle.regle_id} est capté par la mauvaise entrée : {spec!r} "
                f"au lieu de « fichier:{nom} » — commande « {commande} »"
            )


def test_la_table_des_attendus_couvre_toutes_les_regles():
    assert set(_FIXTURE_ATTENDUE) == {r.regle_id for r in ra.REGLES}


def test_chaque_geste_a_une_reponse_en_simulation():
    for geste in ra.GESTES:
        commande = geste.commande.replace(ra.JETON_CHEMIN_LOG, "/var/lib/docker/x.log")
        assert _premiere_entree(commande) is not None, geste.geste_id


def test_le_script_daemon_json_n_est_pas_capte_par_la_lecture():
    """Piège vérifié : le script d'écriture contient « daemon.json ». Sans son
    entrée dédiée en amont, le mode simulation répondrait « voici le fichier »
    à une demande d'écriture."""
    ecriture = ra.geste("ecrire_daemon_json").commande
    assert _premiere_entree(ecriture) != "fichier:daemon_json.txt"


def test_le_script_daemon_json_reprend_le_motif_d_ecriture_sure():
    """Sauvegarde `.bak`, temporaire, validation, `mv` atomique — le motif de
    `core/fail2ban.py`, pas un second inventé pour l'occasion."""
    script = ra.geste("ecrire_daemon_json").commande
    assert ".bak-" in script
    assert "json.tool" in script
    assert "mv " in script
    assert "cp -p" in script


# ============================================================================
#        LES GESTES DOIVENT POUVOIR PASSER PAR `preparer_sudo`
# ============================================================================
# Régression du 26/07/2026 : les gestes étaient écrits en supposant que
# l'utilisateur SSH est root. Sur un compte non-root, la correction de
# `daemon.json` échouait par `PermissionError` — et le script utilisait un
# here-document, ce qui rendait `sudo -S` impossible puisque l'entrée standard
# doit rester libre pour le mot de passe.

_SUDO_EN_TETE = re.compile(r"(?m)^\s*sudo\b")


@pytest.mark.parametrize("geste_id", ["activer_docker_boot", "ecrire_daemon_json",
                                      "vider_log_conteneur"])
def test_les_gestes_privilegies_commencent_par_sudo(geste_id):
    """Écrire dans /etc, /var/lib/docker ou piloter systemd demande root.

    `ui.helpers.preparer_sudo` ne reconnaît que le `sudo` de DÉBUT de commande :
    un `sudo` au milieu réclamerait un terminal qui n'existe pas.
    """
    geste = ra.geste(geste_id)
    assert geste is not None, geste_id
    assert geste.commande.startswith("sudo "), geste.commande[:60]
    assert len(_SUDO_EN_TETE.findall(geste.commande)) == 1


def test_aucun_geste_n_utilise_l_entree_standard():
    """`sudo -S` lit le mot de passe sur stdin : un here-document le mangerait.

    C'est exactement la panne du 26/07/2026. Les programmes embarqués passent
    donc en ARGUMENT (`python3 -c`), jamais par `<<EOF`.
    """
    for geste in ra.GESTES:
        assert "<<" not in geste.commande, geste.geste_id


def test_le_script_daemon_json_reste_lancable_en_une_commande():
    """Un seul `sudo sh -c '<script>'`, et le script se découpe proprement."""
    cmd = ra.geste("ecrire_daemon_json").commande
    jetons = shlex.split(cmd)
    assert jetons[:3] == ["sudo", "sh", "-c"]
    assert len(jetons) == 4
