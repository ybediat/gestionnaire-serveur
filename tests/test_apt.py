"""Tests de la brique 22 (mises à jour système APT) — logique pure, sans Qt.

Couvre : parsing de l'état (pluriel, singulier, zéro, outil absent, stamp
absent, redémarrage sans fichier .pkgs), fraîcheur de l'index, résumé, parsing
de la liste `Inst`, et surtout les GARDES des constructeurs de commandes :
lecture sans sudo, options obligatoires de l'upgrade, refus d'un nom de paquet
malveillant, et absence de toute commande interdite.
"""
import os
from datetime import datetime, timedelta

import pytest

from core.apt import (
    EtatApt,
    PaquetApt,
    build_audit_dpkg_cmd,
    build_etat_cmd,
    build_liste_cmd,
    build_reparation_dpkg_cmd,
    build_update_cmd,
    build_upgrade_cmd,
    build_upgrade_securite_cmd,
    index_age_heures,
    index_lisible,
    index_perime,
    niveau_chip,
    parse_etat,
    parse_liste,
    resume_court,
    valider_noms,
)

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(nom: str) -> str:
    with open(os.path.join(_FIXTURES, nom), "r", encoding="utf-8") as fh:
        return fh.read()


def _etat(check: str, stamp: str = "1784867520", reboot: str = "") -> str:
    return (
        f"@@CHECK\n{check}\n@@STAMP\n{stamp}\n@@REBOOT\n{reboot}\n"
    )


# ============================================================================
#                              PARSE_ETAT
# ============================================================================
def test_parse_etat_fixture_nominale():
    etat = parse_etat(_fixture("apt_etat.txt"))
    assert (etat.total, etat.securite) == (12, 4)
    assert etat.outil_absent is False
    assert etat.reboot is True
    assert etat.reboot_paquets == ("linux-image-generic", "linux-base")
    assert etat.index_epoch > 0


def test_parse_etat_fixture_a_jour():
    etat = parse_etat(_fixture("apt_etat_ajour.txt"))
    assert (etat.total, etat.securite) == (0, 0)
    assert etat.outil_absent is False


def test_parse_etat_fixture_outil_absent():
    """Serveur sans `update-notifier-common` : information neutre, pas une erreur.

    Cette fixture n'est pas dans la table du mode `--fake` (l'état factice
    nominal y est servi) : elle sert ici, à documenter le cas par un test — ce
    que la brique demande, et qui vaut mieux qu'une vérification à l'œil.
    """
    etat = parse_etat(_fixture("apt_etat_absent.txt"))
    assert etat.outil_absent is True
    assert (etat.total, etat.securite) == (-1, -1)
    assert resume_court(etat) == "inconnu"
    assert etat.reboot is False


def test_parse_etat_singulier():
    """Ubuntu écrit au singulier quand il n'y a qu'un paquet — cas réel."""
    etat = parse_etat(_etat(
        "1 package can be updated.\n1 update is a security update."
    ))
    assert (etat.total, etat.securite) == (1, 1)


def test_parse_etat_zero():
    etat = parse_etat(_etat(
        "0 packages can be updated.\n0 updates are security updates."
    ))
    assert (etat.total, etat.securite) == (0, 0)
    assert etat.outil_absent is False


def test_parse_etat_outil_absent():
    """Absence d'`update-notifier-common` : information inconnue, PAS zéro."""
    etat = parse_etat(_etat("INDISPONIBLE"))
    assert etat.outil_absent is True
    assert (etat.total, etat.securite) == (-1, -1)


def test_parse_etat_forme_recente_esm_sans_maj_reelle():
    """Cas réel constaté (brique 22) : Ubuntu Pro/ESM, aucune MAJ actionnable.

    `apt-check` récent écrit un texte différent de l'ancien format, ET les
    « mises à jour de sécurité ESM » ne sont PAS actionnables sans abonnement
    Ubuntu Pro : elles ne doivent JAMAIS compter dans `securite`.
    """
    etat = parse_etat(_etat(
        "Expanded Security Maintenance for Applications is not enabled.\n\n"
        "0 updates can be applied immediately.\n\n"
        "71 additional security updates can be applied with ESM Apps.\n"
        "Learn more about enabling ESM Apps service at https://ubuntu.com/esm"
    ))
    assert etat.outil_absent is False
    assert etat.total == 0
    assert resume_court(etat) == "à jour"


def test_parse_etat_forme_recente_avec_maj_reelles():
    """Même forme récente, mais avec des MAJ standards ET de sécurité réelles."""
    etat = parse_etat(_etat(
        "5 updates can be applied immediately.\n"
        "2 of these are security updates.\n"
        "To see these additional updates run: apt list --upgradable\n\n"
        "71 additional security updates can be applied with ESM Apps."
    ))
    assert etat.outil_absent is False
    assert (etat.total, etat.securite) == (5, 2)   # les 71 ESM ne s'y ajoutent pas


def test_parse_etat_sortie_inattendue_reste_inconnue():
    etat = parse_etat(_etat("bash: apt-check: command not found"))
    assert etat.outil_absent is True
    assert etat.total == -1


def test_parse_etat_stamp_absent():
    etat = parse_etat(_etat("0 packages can be updated.", stamp=""))
    assert etat.index_epoch == 0


def test_parse_etat_reboot_sans_fichier_pkgs():
    """Le fichier `.pkgs` peut manquer : le redémarrage reste requis."""
    etat = parse_etat(_etat("0 packages can be updated.", reboot="OUI"))
    assert etat.reboot is True
    assert etat.reboot_paquets == ()


def test_parse_etat_sans_reboot():
    etat = parse_etat(_etat("0 packages can be updated."))
    assert etat.reboot is False


def test_parse_etat_sortie_vide_ne_leve_pas():
    etat = parse_etat("")
    assert etat.outil_absent is True
    assert etat.reboot is False


# ============================================================================
#                        FRAÎCHEUR / RÉSUMÉ / NIVEAU
# ============================================================================
_MAINTENANT = datetime(2026, 7, 25, 12, 0, 0)


def _etat_age(heures: float) -> EtatApt:
    epoch = int((_MAINTENANT - timedelta(hours=heures)).timestamp())
    return EtatApt(total=0, securite=0, index_epoch=epoch)


def test_index_age_heures():
    assert index_age_heures(_etat_age(5), _MAINTENANT) == pytest.approx(5.0, abs=0.01)
    assert index_age_heures(EtatApt(), _MAINTENANT) is None


def test_index_perime_autour_du_seuil():
    assert index_perime(_etat_age(47), 48, _MAINTENANT) is False
    assert index_perime(_etat_age(49), 48, _MAINTENANT) is True


def test_index_perime_quand_la_date_est_inconnue():
    """On ne peut pas garantir la fraîcheur → on ne la promet pas."""
    assert index_perime(EtatApt(), 48, _MAINTENANT) is True


def test_index_lisible():
    assert index_lisible(EtatApt()) == "inconnue"
    assert "/" in index_lisible(_etat_age(1))


def test_resume_court_quatre_etats():
    assert resume_court(EtatApt(total=-1, outil_absent=True)) == "inconnu"
    assert resume_court(EtatApt(total=0, securite=0)) == "à jour"
    assert resume_court(EtatApt(total=1, securite=0)) == "1 paquet à mettre à jour"
    assert resume_court(EtatApt(total=12, securite=4)) == (
        "12 paquets à mettre à jour, dont 4 de sécurité"
    )


def test_niveau_chip():
    assert niveau_chip(EtatApt(total=0, securite=0)) == "ok"
    assert niveau_chip(EtatApt(total=3, securite=0)) == "warning"
    assert niveau_chip(EtatApt(total=3, securite=1)) == "danger"
    assert niveau_chip(EtatApt(outil_absent=True)) == "warning"


# ============================================================================
#                              PARSE_LISTE
# ============================================================================
def test_parse_liste_fixture():
    paquets = parse_liste(_fixture("apt_liste.txt"))
    assert len(paquets) == 12                                   # le bruit est ignoré
    assert sum(1 for p in paquets if p.securite) == 4           # cohérent avec apt_etat
    premier = paquets[0]
    assert premier.nom == "libssl3t64"
    assert premier.version_actuelle == "3.0.13-0ubuntu3.3"
    assert premier.version_cible == "3.0.13-0ubuntu3.4"
    assert premier.depot == "noble-security"


def test_parse_liste_ligne_sans_version_actuelle():
    paquets = parse_liste("Inst nouveau (1.2 Ubuntu:24.04/noble [all])")
    assert paquets[0].version_actuelle == ""
    assert paquets[0].version_cible == "1.2"
    assert paquets[0].securite is False


def test_parse_liste_vide():
    assert parse_liste("") == []
    assert parse_liste("Reading package lists...\nConf tzdata (1 x/noble [all])") == []


# ============================================================================
#                      CONSTRUCTEURS — LES GARDES
# ============================================================================
def test_lecture_sans_sudo():
    """La décision structurante de la brique, vérifiée par un test."""
    assert "sudo" not in build_liste_cmd()
    assert "sudo" not in build_etat_cmd()
    assert " -s " in build_liste_cmd()          # simulation : aucun droit requis


def test_etat_cmd_force_la_locale_anglaise():
    """apt-check traduit son message : sans LC_ALL=C, un serveur en français
    retomberait sur « inconnu » — outil pourtant installé (bug réel corrigé)."""
    assert "LC_ALL=C" in build_etat_cmd()


def test_etat_cmd_ne_peut_pas_echouer_sur_un_systeme_sans_outil():
    cmd = build_etat_cmd()
    assert "|| echo INDISPONIBLE" in cmd
    assert cmd.rstrip("'").endswith("true")


def test_upgrade_cmd_options_obligatoires():
    cmd = build_upgrade_cmd()
    assert "DEBIAN_FRONTEND=noninteractive" in cmd
    assert " -y " in cmd
    assert "--force-confold" in cmd             # jamais d'écrasement d'une config
    assert "--force-confnew" not in cmd
    assert "--no-remove" in cmd              # un dist-upgrade ne supprime jamais
    assert cmd.startswith("sudo ")


def test_upgrade_interactif_garde_y_et_utilise_readline():
    cmd = build_upgrade_cmd(interactif=True)
    assert "DEBIAN_FRONTEND=readline" in cmd
    assert "DEBIAN_FRONTEND=noninteractive" not in cmd
    assert " -y " in cmd
    assert "--force-confold" in cmd
    assert "--no-remove" in cmd


def test_update_cmd():
    assert build_update_cmd() == "sudo apt-get update"


def test_audit_dpkg_est_une_lecture_sans_sudo():
    assert build_audit_dpkg_cmd() == "dpkg --audit"


def test_reparation_dpkg_interactive_conserve_les_configs():
    cmd = build_reparation_dpkg_cmd(interactif=True)
    assert cmd.startswith("sudo DEBIAN_FRONTEND=readline dpkg ")
    assert "--force-confdef" in cmd
    assert "--force-confold" in cmd
    assert "--configure -a" in cmd


def test_reparation_dpkg_sans_pty_est_noninteractive():
    assert "DEBIAN_FRONTEND=noninteractive" in build_reparation_dpkg_cmd()


def test_upgrade_securite_liste_explicite():
    cmd = build_upgrade_securite_cmd([
        PaquetApt("openssl", "3.0.1", "3.0.2", "noble-security"),
        PaquetApt("libssl3t64", "3.0.1", "3.0.2", "noble-security"),
    ])
    assert "dist-upgrade" not in cmd
    assert cmd.endswith("install openssl=3.0.2 libssl3t64=3.0.2")
    assert "--force-confold" in cmd
    assert "--no-remove" in cmd


def test_upgrade_securite_interactif_reste_cible():
    cmd = build_upgrade_securite_cmd([
        PaquetApt("openssl", "3.0.1", "3.0.2", "noble-security"),
    ], interactif=True)
    assert "DEBIAN_FRONTEND=readline" in cmd
    assert "dist-upgrade" not in cmd
    assert cmd.endswith("install openssl=3.0.2")


@pytest.mark.parametrize(
    "nom",
    ["foo; rm -r /", "foo && reboot", "foo bar", "$(id)", "`whoami`", "--option", ""],
)
def test_nom_de_paquet_malveillant_rejete(nom):
    """Les noms viennent du serveur : ils ne sont JAMAIS concaténés sans contrôle."""
    with pytest.raises(ValueError):
        build_upgrade_securite_cmd([
            PaquetApt(nom, "1", "2", "noble-security")
        ])


def test_liste_vide_rejetee():
    with pytest.raises(ValueError):
        build_upgrade_securite_cmd([])


def test_upgrade_securite_refuse_un_paquet_non_securite():
    with pytest.raises(ValueError):
        build_upgrade_securite_cmd([
            PaquetApt("curl", "1", "2", "noble-updates")
        ])


def test_upgrade_securite_refuse_une_version_invalide():
    for version in ("", "2\ncommande", "2;commande", "$(id)"):
        with pytest.raises(ValueError):
            build_upgrade_securite_cmd([
                PaquetApt("openssl", "1", version, "noble-security")
            ])


def test_valider_noms_accepte_les_noms_reels():
    assert valider_noms(["linux-image-generic", "python3.12", "libssl3t64",
                         "g++", "foo:i386"]) == [
        "linux-image-generic", "python3.12", "libssl3t64", "g++", "foo:i386"
    ]


def test_aucune_commande_interdite_ni_hors_perimetre():
    """CLAUDE.md interdit `rm -r`/`prune` ; la brique refuse reboot et autoremove.

    On inspecte les commandes RÉELLEMENT produites : c'est ce qui part sur le
    serveur. (Le module en parle dans ses commentaires, et c'est très bien.)
    """
    commandes = [
        build_etat_cmd(), build_liste_cmd(), build_update_cmd(), build_upgrade_cmd(),
        build_upgrade_securite_cmd([
            PaquetApt("openssl", "1", "2", "noble-security"),
            PaquetApt("linux-image-generic", "1", "2", "noble-security"),
        ]),
    ]
    interdits = ["rm -r", "system prune", "volume prune", "autoremove",
                 "do-release-upgrade", "shutdown"]
    for cmd in commandes:
        for interdit in interdits:
            assert interdit not in cmd, f"{interdit} dans {cmd}"
        # `reboot` n'apparaît QUE comme lecture de /var/run/reboot-required.
        sans_lecture = cmd.replace("/var/run/reboot-required.pkgs", "").replace(
            "/var/run/reboot-required", ""
        )
        assert "reboot" not in sans_lecture, cmd
