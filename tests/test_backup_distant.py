"""tests/test_backup_distant.py — réplication vers un second serveur (brique 59/60/62).

Couvre `core/backup_distant.py` : activation/désactivation de la cible, la
commande `rsync` de push (liste de dossiers, brique 60) — en particulier la
garde de sécurité « jamais --delete ni --remove-source-files » (CLAUDE.md,
§Brique 59) —, `dossiers_a_repliquer` (sélection par source, brique 60), et la
RÉCUPÉRATION (brique 62) : `build_list_cmd`/`build_pull_cmd` (remote → local,
`--ignore-existing`, jamais `--delete`) et la garde de reconstruction
automatique (`garde_cle_distante_reconstruction`).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

import pytest

from core.backup_distant import (
    CHEMIN_CLE_DISTANTE_DEFAUT,
    CibleDistante,
    build_list_cmd,
    build_pull_cmd,
    build_push_cmd,
    build_ecrire_known_hosts_cmd,
    build_retention_distante_cmd,
    chemin_known_hosts,
    contenu_known_hosts,
    empreinte_sha256,
    expliquer_echec_ssh,
    lire_cles_hote,
    chemin_cle_distante,
    cible_distante,
    construire_script_compte_distant,
    dossiers_a_repliquer,
    resume_sources_repliquees,
    GARDER_MIN_DISTANT,
    MARQUEUR_RRSYNC_ANCIEN,
    build_lire_etat_envoi_cmd,
    chemin_etat_envoi,
    libelle_etat_envoi,
    ligne_ecrire_etat_envoi,
    lire_etat_envoi,
    garde_cle_distante_reconstruction,
    hote_connexion_est_local,
    normaliser_dossier_distant,
    normaliser_hote_distant,
)
from core.backup_sources import SourceSauvegarde


class DummyConfig:
    def __init__(self, **valeurs):
        self._valeurs = valeurs

    def get(self, key, default=None):
        return self._valeurs.get(key, default)


# --------------------------------------------- normaliser_dossier_distant (59)
def test_dossier_distant_vide_conserve_le_defaut():
    assert normaliser_dossier_distant("") == "/srv/sauvegardes-recues"


def test_dossier_distant_personnalise_est_normalise():
    assert normaliser_dossier_distant(" /mnt/disque//archives/ ") == "/mnt/disque/archives"


def test_dossier_distant_refuse_relatif_racine_et_systeme():
    import pytest

    for chemin in (
        "sauvegardes", "/", "/etc/backups", "/proc/copie", r"C:\backups",
        "/mnt/avec'quote", '/mnt/avec"quote',
    ):
        with pytest.raises(ValueError):
            normaliser_dossier_distant(chemin)


# ----------------------------------------------- adresse de réplication (59)
def test_hote_connexion_reconnait_les_adresses_locales():
    assert hote_connexion_est_local("192.168.1.50")
    assert hote_connexion_est_local("10.0.0.4")
    assert hote_connexion_est_local("100.64.1.2")  # plage CGNAT, non publique
    assert hote_connexion_est_local("serveur.local")
    assert hote_connexion_est_local("nas")


def test_hote_connexion_ne_classe_pas_domaine_ou_ip_publique_comme_local():
    assert not hote_connexion_est_local("backup.exemple.fr")
    assert not hote_connexion_est_local("1.1.1.1")


def test_normaliser_hote_accepte_domaine_ipv4_et_ipv6():
    assert normaliser_hote_distant(" backup.exemple.fr. ") == "backup.exemple.fr"
    assert normaliser_hote_distant("203.0.113.10") == "203.0.113.10"
    assert normaliser_hote_distant("[2001:db8::10]") == "2001:db8::10"


def test_normaliser_hote_refuse_url_port_et_compte():
    import pytest

    for hote in ("", "https://exemple.fr", "exemple.fr:2222", "user@exemple.fr"):
        with pytest.raises(ValueError):
            normaliser_hote_distant(hote)


def _cible(**overrides) -> CibleDistante:
    defauts = dict(
        host="192.168.1.60", port=22, user="backupdrop",
        dir="/srv/sauvegardes-recues", key_path="/home/user/.backup-distant/id_backup",
    )
    defauts.update(overrides)
    return CibleDistante(**defauts)


# ------------------------------------------------------------- cible_distante
def test_cible_distante_absente_si_desactivee():
    config = DummyConfig(backup_remote_enabled=False, backup_remote_host="192.168.1.60")
    assert cible_distante(config) is None


def test_cible_distante_absente_si_hote_vide():
    config = DummyConfig(backup_remote_enabled=True, backup_remote_host="")
    assert cible_distante(config) is None


def test_cible_distante_absente_par_defaut():
    # Un profil neuf (PROFIL_DEFAULTS) : réplication désactivée, aucun hôte.
    assert cible_distante(DummyConfig()) is None


def test_cible_distante_peuplee():
    config = DummyConfig(
        backup_remote_enabled=True,
        backup_remote_host="192.168.1.60",
        backup_remote_port=2222,
        backup_remote_user="backupdrop",
        backup_remote_dir="/srv/sauvegardes-recues",
        backup_remote_key_path="/home/user/.backup-distant/id_backup",
    )
    assert cible_distante(config) == _cible(port=2222)


# ------------------------------------------------------------- build_push_cmd
def test_build_push_cmd_jamais_delete_ni_remove_source():
    cmd = build_push_cmd(_cible(), ["/srv/backups/nextcloud"])
    assert "--delete" not in cmd
    assert "--remove-source-files" not in cmd


def test_build_push_cmd_hote_port_utilisateur():
    cmd = build_push_cmd(_cible(port=2222), ["/srv/backups/nextcloud"])
    assert "backupdrop@192.168.1.60:" in cmd
    assert "-p 2222" in cmd


def test_build_push_cmd_encadre_ipv6_pour_rsync():
    cmd = build_push_cmd(_cible(host="2001:db8::10"), ["/srv/backups/nextcloud"])
    assert "backupdrop@[2001:db8::10]:" in cmd


def test_build_push_cmd_destination_sans_le_dossier_distant():
    # rrsync <dir> (voir construire_script_compte_distant) fait déjà un
    # chdir(<dir>) côté serveur : le redonner côté client double le chemin
    # ("/srv/sauvegardes-recues/srv/sauvegardes-recues"), constaté le
    # 27/08/2026 sur le vrai serveur.
    cmd = build_push_cmd(_cible(), ["/srv/backups/nextcloud"])
    assert "sauvegardes-recues" not in cmd
    assert cmd.rstrip().endswith(". backupdrop@192.168.1.60: )")


def test_build_push_cmd_cle_chemin_resolu_sans_tilde():
    cmd = build_push_cmd(_cible(), ["/srv/backups/nextcloud"])
    assert "-i /home/user/.backup-distant/id_backup" in cmd
    assert "~" not in cmd


def test_build_push_cmd_refuse_tilde_et_dossiers_non_voisins():
    # Un `~` serait quoté par shlex (donc PAS développé) : chemins absolus
    # seulement (voir modules/installation.py). Tous les dossiers partagent
    # le même parent (`<destination>/<id>`), dans lequel le push se place.
    with pytest.raises(ValueError):
        build_push_cmd(_cible(), ["~/test"])
    with pytest.raises(ValueError):
        build_push_cmd(_cible(), ["/srv/a/nextcloud", "/srv/b/metier"])
    with pytest.raises(ValueError):
        build_push_cmd(_cible(), [])


def test_build_push_cmd_source_sans_double_slash():
    # Qu'un chemin porte déjà un '/' final ou non, le résultat est le même.
    cmd_sans = build_push_cmd(_cible(), ["/srv/backups/nextcloud"])
    cmd_avec = build_push_cmd(_cible(), ["/srv/backups/nextcloud/"])
    assert cmd_sans == cmd_avec
    assert "cd /srv/backups &&" in cmd_sans


def test_build_push_cmd_plusieurs_dossiers_sources():
    cmd = build_push_cmd(_cible(), ["/srv/backups/nextcloud", "/srv/backups/metier"])
    # Un seul appel rsync, les deux sources listées par `find` avant lui.
    assert "find nextcloud metier " in cmd
    assert cmd.count("rsync ") == 1
    assert "[ -d nextcloud ] || [ -d metier ]" in cmd


def test_build_push_cmd_seulement_les_fichiers_recents():
    # Moyen 4 de la relecture du 11/12/2026 : un paquet plus vieux que la
    # rétention de B était renvoyé à chaque push puis purgé à 4 h.
    cmd = build_push_cmd(_cible(retention_jours=7), ["/srv/backups/nextcloud"])
    assert "-mtime -7" in cmd
    assert "! -name '.*'" in cmd
    assert "--files-from=-" in cmd and "--from0" in cmd
    # Sous-shell : le `cd` ne déplace jamais le script cron.
    assert cmd.startswith("( cd ") and cmd.endswith(" )")


# --------------------------------------------------------- build_list_cmd (62)
def test_build_list_cmd_lecture_seule():
    cmd = build_list_cmd(_cible())
    assert "--list-only" in cmd
    # Lecture seule stricte : aucun verbe qui déplace ou efface.
    for interdit in ("--delete", "--remove-source-files", "-az", "--ignore-existing"):
        assert interdit not in cmd


def test_build_list_cmd_destination_sans_le_dossier_distant():
    # Même piège que le push : `rrsync <dir>` fait déjà le chdir côté serveur.
    cmd = build_list_cmd(_cible())
    assert "sauvegardes-recues" not in cmd
    assert cmd.rstrip().endswith("backupdrop@192.168.1.60:")


def test_build_list_cmd_cle_port():
    cmd = build_list_cmd(_cible(port=2222))
    assert "-i /home/user/.backup-distant/id_backup" in cmd
    assert "-p 2222" in cmd
    assert "~" not in cmd


# --------------------------------------------------------- build_pull_cmd (62)
def test_build_pull_cmd_jamais_delete_toujours_ignore_existing():
    cmd = build_pull_cmd(_cible(), "/srv/backups")
    assert "--delete" not in cmd
    assert "--remove-source-files" not in cmd
    assert "--ignore-existing" in cmd


def test_build_pull_cmd_sens_remote_vers_local():
    # La source est le second serveur, la destination le dossier local — jamais
    # l'inverse (ce serait un push déguisé).
    cmd = build_pull_cmd(_cible(), "/srv/backups")
    i_remote = cmd.index("backupdrop@192.168.1.60:")
    i_local = cmd.rindex("/srv/backups/")
    assert i_remote < i_local


def test_build_pull_cmd_destination_distante_sans_le_dossier_confine():
    cmd = build_pull_cmd(_cible(), "/srv/backups")
    assert "sauvegardes-recues" not in cmd


def test_build_pull_cmd_sans_sous_dossier_recupere_tout():
    # Un '/' final en trop sur dest_dir est toléré (comme le push).
    cmd = build_pull_cmd(_cible(), "/srv/backups/")
    assert "backupdrop@192.168.1.60: " in cmd          # racine confinée, aucun id
    assert cmd.rstrip().endswith("/srv/backups/")
    assert cmd == build_pull_cmd(_cible(), "/srv/backups")


def test_build_pull_cmd_sous_dossier_ajoute_des_deux_cotes():
    cmd = build_pull_cmd(_cible(), "/srv/backups", sous_dossier="metier")
    assert "backupdrop@192.168.1.60:metier/" in cmd
    assert "/srv/backups/metier/" in cmd


def test_build_pull_cmd_sous_dossier_none_absent_des_deux_cotes():
    cmd = build_pull_cmd(_cible(), "/srv/backups", sous_dossier=None)
    assert "metier" not in cmd


# ------------------------------------------------------ chemin_cle_distante (62)
def test_chemin_cle_distante_defaut_si_reglage_vide():
    assert chemin_cle_distante(DummyConfig()) == CHEMIN_CLE_DISTANTE_DEFAUT
    assert chemin_cle_distante(DummyConfig(backup_remote_key_path="")) == CHEMIN_CLE_DISTANTE_DEFAUT


def test_chemin_cle_distante_reglage_prioritaire():
    config = DummyConfig(backup_remote_key_path="/home/svc/.ssh/id_backup")
    assert chemin_cle_distante(config) == "/home/svc/.ssh/id_backup"


# ---------------------------------------- garde_cle_distante_reconstruction (62)
def test_garde_cle_distante_pas_de_lien_configure():
    assert garde_cle_distante_reconstruction("", False) is None
    assert garde_cle_distante_reconstruction("   ", True) is None


def test_garde_cle_distante_lien_et_cle_presente():
    assert garde_cle_distante_reconstruction("192.168.1.60", True) is None


def test_garde_cle_distante_lien_mais_cle_absente_bloque():
    msg = garde_cle_distante_reconstruction("192.168.1.60", False)
    assert msg
    assert "Sauvegarde vers un second serveur" in msg


# ------------------------------------------------------- dossiers_a_repliquer
def _source(id_: str, copie_distante: bool) -> SourceSauvegarde:
    return SourceSauvegarde(id=id_, libelle=id_, copie_distante=copie_distante)


def test_dossiers_a_repliquer_ne_retient_que_les_sources_cochees():
    sources = [_source("nextcloud", True), _source("listmonk", False)]
    assert dossiers_a_repliquer("/srv/backups", sources) == ["/srv/backups/nextcloud"]


def test_dossiers_a_repliquer_ignore_les_fichiers_dune_source_non_cochee():
    # Même dossier de destination : la source non cochée n'apparaît jamais,
    # même si son sous-dossier vit juste à côté de celui d'une source cochée.
    sources = [_source("metier", True), _source("nextcloud", False)]
    dossiers = dossiers_a_repliquer("/srv/backups", sources)
    assert dossiers == ["/srv/backups/metier"]
    assert "/srv/backups/nextcloud" not in dossiers


def test_dossiers_a_repliquer_vide_si_aucune_source_cochee():
    assert dossiers_a_repliquer("/srv/backups", [_source("nextcloud", False)]) == []


def test_dossiers_a_repliquer_slash_final_tolere():
    sources = [_source("nextcloud", True)]
    assert dossiers_a_repliquer("/srv/backups/", sources) == ["/srv/backups/nextcloud"]


# ------------------------------------------------ build_retention_distante_cmd
def test_build_retention_distante_cmd():
    cmd = build_retention_distante_cmd("/srv/sauvegardes-recues", 30)
    assert "-mtime +30 -delete" in cmd
    # Plancher : les GARDER_MIN_DISTANT paquets complets les plus récents
    # de chaque dossier restent (jamais un fichier daté dans le futur).
    assert f"head -n {GARDER_MIN_DISTANT}" in cmd
    assert "! -newermt now" in cmd
    assert "/srv/sauvegardes-recues/*/" in cmd
    # Pas de `%` : cron le lirait comme une fin de ligne.
    assert "%" not in cmd


def test_retention_atteint_les_archives_rangees_par_source():
    cmd = build_retention_distante_cmd("/srv/sauvegardes-recues", 30)
    assert "-maxdepth 2" in cmd


def test_build_retention_distante_cmd_a_cinq_champs_de_planification():
    # Sans eux, `crontab -` refuse la ligne ("-":0: bad minute) : `find` serait
    # lu comme le champ minute. Constaté sur le vrai serveur le 27/08/2026.
    cmd = build_retention_distante_cmd("/srv/sauvegardes-recues", 30)
    champs = cmd.split()
    assert champs[:5] == ["0", "4", "*", "*", "*"]
    assert champs[5] == "for"


# ------------------------------------------------ construire_script_compte_distant
_CLE_TEST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI test backup-distant"


def test_script_compte_distant_un_seul_sudo():
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    assert script.count("sudo") == 1
    assert script.startswith("sudo sh -c ")


def test_script_compte_distant_aucune_commande_interdite():
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    for interdite in ("docker system prune", "docker volume prune", "rm -r", "mkfs", " dd "):
        assert interdite not in script


def test_script_compte_distant_cle_forcee_sur_rrsync():
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    assert "rrsync" in script
    assert "/srv/sauvegardes-recues" in script
    assert _CLE_TEST in script
    # Repli .gz : le paquet rsync livre parfois rrsync compressé selon la version.
    assert "gunzip" in script


def test_script_compte_distant_retention_via_pipe_pas_input_data():
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    # La rétention passe par un pipe interne au script (pas de here-doc ni de
    # `crontab -u … -` isolé qui se disputerait l'entrée standard avec sudo -S).
    assert "| crontab -u backupdrop -" in script
    assert "<<" not in script


def test_script_compte_distant_shell_normal_jamais_nologin():
    # nologin refuse d'exécuter la commande forcée de authorized_keys
    # ("protocol version mismatch -- is your shell clean?", constaté le
    # 27/08/2026) : le compte doit avoir un vrai shell, et le corriger même
    # si le compte existe déjà (essai précédent avec nologin).
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    assert "nologin" not in script
    assert "--shell /bin/sh" in script
    assert "usermod --shell /bin/sh backupdrop" in script


def test_script_compte_distant_supprime_motd_sans_toucher_sshd():
    # `.hushlogin` seul coupe MOTD/dernière connexion (via PAM) : aucun drop-in
    # sshd n'est écrit pour ce compte. `PrintMotd`/`PrintLastLog` dans un bloc
    # `Match` faisaient échouer `sshd -t` (« not allowed within a Match block »,
    # constaté le 11/09/2026) — régression à ne pas réintroduire.
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    assert ".hushlogin" in script
    assert "Match User" not in script
    assert "PrintMotd" not in script
    assert "PrintLastLog" not in script
    assert "sshd_config.d" not in script
    assert "sshd -t" not in script


def test_script_compte_distant_ouvre_traversee_des_parents():
    # `chown` sur le seul dossier final ne suffit pas si un ancêtre (ex. un
    # point de montage dédié, `750 admin:admin`) bloque la traversée — constaté
    # le 11/09/2026 (`rrsync`/os.open : Permission denied malgré un dossier
    # final bien chowné). `o+x` seul (jamais `o+r`) : entrer, pas lister.
    script = construire_script_compte_distant(
        "backupdrop", "/mnt/backup/sauvegardes-recues", _CLE_TEST, 30
    )
    assert "chmod o+x /mnt\n" in script
    assert "chmod o+x /mnt/backup\n" in script
    assert "chmod o+x /mnt/backup/sauvegardes-recues" not in script
    assert "chmod o+r" not in script
    # Racine jamais touchée.
    assert "chmod o+x /\n" not in script

    # Un dossier à un seul niveau (`/srv/...`) n'a qu'un ancêtre à ouvrir.
    script_srv = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    assert script_srv.count("chmod o+x") == 1
    assert "chmod o+x /srv\n" in script_srv


# ------------------------------------- identité du second serveur (11/12/2026)
_CLE_ED = "AAAAC3NzaC1lZDI1NTE5AAAAIOpg4lh/+HlyDjsf2ywrL2qnlWaA2DzKOkGuKhJz3ey9"

# Message réel reçu le 11/12/2026 (second serveur réinstallé, ancienne clé
# dans le ~/.ssh/known_hosts personnel du primaire).
_MESSAGE_CLE_CHANGEE = """@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @
@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!
Offending ECDSA key in /home/ubuntu/.ssh/known_hosts:3
Host key for [203.0.113.5]:1312 has changed and you have requested strict checking.
Host key verification failed.
rsync: connection unexpectedly closed (0 bytes received so far) [sender]
rsync error: unexplained error (code 255) at io.c(303) [sender=3.5.2]
"""


def test_commandes_rsync_utilisent_le_known_hosts_dedie():
    # Push, listing et récupération : jamais le ~/.ssh/known_hosts personnel.
    cible = _cible()
    for cmd in (
        build_push_cmd(cible, ["/srv/backups/nextcloud"]),
        build_list_cmd(cible),
        build_pull_cmd(cible, "/srv/backups"),
    ):
        assert "UserKnownHostsFile=" in cmd
        assert "HostKeyAlias=second-serveur-sauvegardes" in cmd
        assert ".ssh/known_hosts" not in cmd
        # Jamais de vérification désactivée.
        assert "StrictHostKeyChecking=no" not in cmd
        assert "/dev/null" not in cmd


def test_identite_toujours_verifiee_strictement():
    # Faible 9 de la relecture du 11/12/2026 : `accept-new` faisait confiance
    # à la première machine venue quand le known_hosts dédié manquait.
    cible = _cible()
    for cmd in (
        build_push_cmd(cible, ["/a/b"]),
        build_list_cmd(cible),
        build_pull_cmd(cible, "/srv/backups"),
    ):
        assert "StrictHostKeyChecking=yes" in cmd
        assert "accept-new" not in cmd


def test_chemin_known_hosts_a_cote_de_la_cle():
    assert chemin_known_hosts("/home/u/.backup-distant/id_backup") == (
        "/home/u/.backup-distant/known_hosts"
    )
    assert chemin_known_hosts("") == "~/.backup-distant/known_hosts"


def test_lire_cles_hote_normalise_et_filtre():
    sortie = (
        f"ssh-ed25519 {_CLE_ED} root@b\r\n"
        f"SSH-ED25519\u00a0{_CLE_ED}  doublon\n"     # casse, insécable, doublon
        "ssh-dss AAAAB3NzaC1kc3M= vieux\n"          # type refusé
        "ssh-rsa pas_du_base64! x\n"                # blob invalide
        "\n"
    )
    assert lire_cles_hote(sortie) == [("ssh-ed25519", _CLE_ED)]
    assert lire_cles_hote("") == []
    assert lire_cles_hote(None) == []


def test_contenu_known_hosts_sous_alias():
    contenu = contenu_known_hosts([("ssh-ed25519", _CLE_ED)])
    assert contenu == f"second-serveur-sauvegardes ssh-ed25519 {_CLE_ED}\n"


def test_empreinte_au_format_openssh():
    empreinte = empreinte_sha256(_CLE_ED)
    assert empreinte.startswith("SHA256:")
    assert not empreinte.endswith("=")


def test_ecriture_known_hosts_atomique_sans_rm():
    cmd = build_ecrire_known_hosts_cmd("/home/u/.backup-distant/id_backup")
    assert "umask 077" in cmd
    assert "cat > /home/u/.backup-distant/known_hosts.tmp" in cmd
    assert "mv -f /home/u/.backup-distant/known_hosts.tmp /home/u/.backup-distant/known_hosts" in cmd
    assert "rm " not in cmd
    assert ".ssh/known_hosts" not in cmd
    # `~` développé par le shell via $HOME (pas entre guillemets simples).
    cmd_tilde = build_ecrire_known_hosts_cmd("~/.backup-distant/id_backup")
    assert '"$HOME"/.backup-distant/known_hosts' in cmd_tilde
    assert "'~" not in cmd_tilde


def test_expliquer_cle_changee():
    cible = _cible(host="203.0.113.5", port=1312)
    message = expliquer_echec_ssh(_MESSAGE_CLE_CHANGEE, cible)
    assert message is not None
    assert "203.0.113.5:1312" in message
    assert "Créer le compte restreint" in message
    assert "@@@" not in message


def test_expliquer_identite_inconnue():
    message = expliquer_echec_ssh(
        "No ED25519 host key is known for second-serveur-sauvegardes and you "
        "have requested strict checking.\nHost key verification failed.\n"
    )
    assert message is not None and "pas encore mémorisée" in message


def test_expliquer_autres_cas_et_inconnu():
    cible = _cible()
    assert "refuse la clé" in expliquer_echec_ssh(
        "backupdrop@h: Permission denied (publickey).", cible
    )
    assert "Connexion refusée" in expliquer_echec_ssh(
        "ssh: connect to host h port 22: Connection refused", cible
    )
    assert "ne répond pas" in expliquer_echec_ssh(
        "ssh: connect to host h port 22: Connection timed out", cible
    )
    assert expliquer_echec_ssh("rsync: mkdir failed: Permission denied (13)", cible) is None
    assert expliquer_echec_ssh("", cible) is None


# --------------------------------------------------- resume_sources_repliquees
def test_resume_sources_repliquees_separe_envoyees_et_locales():
    # Cas réel : petits services envoyés, gros cloud gardé seulement en local.
    sources = [
        SourceSauvegarde(id="opencloud", libelle="OpenCloud", copie_distante=False),
        SourceSauvegarde(id="vaultwarden", libelle="Vaultwarden", copie_distante=True),
        SourceSauvegarde(id="listmonk", libelle="Listmonk", copie_distante=True),
    ]
    assert resume_sources_repliquees(sources) == (["Listmonk", "Vaultwarden"], ["OpenCloud"])


def test_resume_sources_repliquees_tri_normalise_et_repli_sur_id():
    # Accent et casse ne dérangent pas le tri ; libellé vide → identifiant.
    sources = [
        SourceSauvegarde(id="z", libelle="zèbre", copie_distante=True),
        SourceSauvegarde(id="e", libelle="Écrits", copie_distante=True),
        SourceSauvegarde(id="metier", libelle="  ", copie_distante=True),
    ]
    assert resume_sources_repliquees(sources) == (["Écrits", "metier", "zèbre"], [])


# ------------------------------------------------ relecture du 11/12/2026
def test_hote_ipv6_publique_n_est_pas_locale():
    assert hote_connexion_est_local("2a01:e0a:1:2::3") is False
    assert hote_connexion_est_local("fe80::1") is True
    assert hote_connexion_est_local("fd00::5") is True
    assert hote_connexion_est_local("serveur") is True


def test_script_compte_distant_rrsync_sans_suppression():
    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", _CLE_TEST, 30
    )
    # Options détectées dans l'aide : une option inconnue casserait rrsync.
    assert '-help </dev/null' in script
    assert 'RRCMD="$RRCMD -no-del"' in script
    assert 'RRCMD="$RRCMD -no-overwrite"' in script
    assert MARQUEUR_RRSYNC_ANCIEN in script
    assert '"$RRCMD"' in script


def test_list_et_pull_ignorent_le_test_de_liaison():
    assert "--exclude=/test-liaison/" in build_list_cmd(_cible())
    assert "--exclude=/test-liaison/" in build_pull_cmd(_cible(), "/srv/backups")


def test_etat_envoi_chemin_et_lecture():
    cle = "/home/user/.backup-distant/id_backup"
    assert chemin_etat_envoi(cle) == "/home/user/.backup-distant/dernier-envoi"
    assert build_lire_etat_envoi_cmd(cle).startswith(
        "cat /home/user/.backup-distant/dernier-envoi"
    )
    assert "$REPLI" in ligne_ecrire_etat_envoi(cle)
    assert lire_etat_envoi("0 1797019200\r\n") == (True, 1797019200)
    assert lire_etat_envoi("\u00a012  1797019200") == (False, 1797019200)
    assert lire_etat_envoi("") is None
    assert lire_etat_envoi("abc def") is None


def test_libelle_etat_envoi():
    phrase, echec = libelle_etat_envoi(None)
    assert not echec and "Aucun envoi" in phrase
    phrase, echec = libelle_etat_envoi((False, 1797019200))
    assert echec and "ÉCHEC" in phrase
    assert re.search(r"\d{2}/\d{2}/\d{4}", phrase)
    phrase, echec = libelle_etat_envoi((True, 1797019200))
    assert not echec and "réussi" in phrase


_SH = shutil.which("sh")
_RSYNC = shutil.which("rsync")
_RRSYNC = shutil.which("rrsync")


def _executer(cmd: str, **kwargs) -> int:
    return subprocess.run([_SH, "-c", cmd], capture_output=True, text=True, **kwargs).returncode


@pytest.mark.skipif(not _SH, reason="sh absent (Windows)")
def test_retention_garde_les_plus_recents(tmp_path):
    # Vraie exécution de la ligne cron sur un dossier jetable.
    recu = tmp_path / "recu"
    (recu / "nextcloud").mkdir(parents=True)
    maintenant = time.time()
    for i in range(1, 6):
        f = recu / "nextcloud" / f"p{i}"
        f.write_text("x")
        os.utime(f, (maintenant - i * 10 * 86400,) * 2)
    seul = recu / "racine"
    seul.write_text("z")
    os.utime(seul, (maintenant - 90 * 86400,) * 2)
    cachee = recu / "nextcloud" / ".reste.part"
    cachee.write_text("h")
    os.utime(cachee, (maintenant - 90 * 86400,) * 2)
    ligne = build_retention_distante_cmd(recu.as_posix(), 30)
    assert _executer(ligne.split(" ", 5)[5]) == 0
    restants = sorted(p.name for p in (recu / "nextcloud").iterdir())
    # p1..p3 (les 3 plus récents) gardés, p4/p5 (40 et 50 jours) supprimés,
    # le fichier caché trop vieux aussi ; le seul fichier de la racine reste.
    assert restants == ["p1", "p2", "p3"]
    assert seul.exists()


@pytest.mark.skipif(not (_SH and _RSYNC and _RRSYNC), reason="rsync/rrsync absents")
def test_push_reel_avec_rrsync_no_del(tmp_path):
    """Chaîne complète sans réseau : un faux `ssh` lance `rrsync` comme le
    ferait `command=` dans authorized_keys. Vérifie l'envoi des seuls
    fichiers récents et le refus de `--delete` côté B."""
    src = tmp_path / "src"
    (src / "nextcloud").mkdir(parents=True)
    (src / "nextcloud" / "recent").write_text("1")
    vieux = src / "nextcloud" / "vieux"
    vieux.write_text("2")
    os.utime(vieux, (time.time() - 40 * 86400,) * 2)
    (src / "nextcloud" / ".partiel").write_text("3")
    dst = tmp_path / "dst"
    dst.mkdir()
    faux_ssh = tmp_path / "faux_ssh"
    faux_ssh.write_text(
        "#!/bin/sh\n"
        'while [ "$1" != "hote" ]; do shift; done; shift\n'
        'SSH_ORIGINAL_COMMAND="$*"; export SSH_ORIGINAL_COMMAND\n'
        f'exec {_RRSYNC} -no-del {dst.as_posix()}\n'
    )
    faux_ssh.chmod(0o755)
    cible = _cible(host="hote", retention_jours=30)
    cmd = build_push_cmd(cible, [(src / "nextcloud").as_posix()])
    cmd = cmd.replace("rsync -e 'ssh ", f"rsync -e '{faux_ssh.as_posix()} ", 1)
    assert _executer(cmd) == 0
    assert sorted(p.name for p in (dst / "nextcloud").iterdir()) == ["recent"]
    vide = tmp_path / "vide"
    vide.mkdir()
    effacer = (
        f"rsync -e {faux_ssh.as_posix()} -a --delete {vide.as_posix()}/ hote:nextcloud/"
    )
    assert _executer(effacer) != 0
    assert (dst / "nextcloud" / "recent").exists()


@pytest.mark.skipif(not _SH, reason="sh absent (Windows)")
def test_retention_plancher_seulement_sur_les_vrais_paquets(tmp_path):
    """Relecture du 21/12/2026 : des morceaux de nuits ratées, ou des fichiers
    datés dans le futur (clé volée), ne prennent plus la place des paquets."""
    recu = tmp_path / "recu"
    app = recu / "app"
    app.mkdir(parents=True)
    maintenant = time.time()

    def poser(nom, jours):
        f = app / nom
        f.write_text("x")
        os.utime(f, (maintenant - jours * 86400,) * 2)

    for i, jours in enumerate((40, 50, 60, 70), start=1):
        poser(f"app_2026110{i}-043000.gsbackup", jours)
    poser("app_20261201-043000.tar.gz", 35)            # morceau d'une nuit ratée
    for i in range(3):
        poser(f"app_2027010{i + 1}-043000.gsbackup", -100)  # datés dans le futur
    poser("app_20261102-120000.partiel.gsbackup", 45)  # paquet partiel fait à la main
    ligne = build_retention_distante_cmd(recu.as_posix(), 30)
    assert _executer(ligne.split(" ", 5)[5]) == 0
    restants = sorted(p.name for p in app.iterdir())
    assert restants == [
        "app_20261101-043000.gsbackup", "app_20261102-043000.gsbackup",
        "app_20261103-043000.gsbackup",
        "app_20270101-043000.gsbackup", "app_20270102-043000.gsbackup",
        "app_20270103-043000.gsbackup",
    ]


@pytest.mark.skipif(not _SH, reason="sh absent (Windows)")
def test_push_sans_fichier_recent_n_est_pas_reussi(tmp_path):
    """Relecture du 21/12/2026 (F1) : rien de récent à envoyer = échec lisible,
    plus un « réussi » alors que rien n'est parti."""
    from core.backup_distant import CODE_RIEN_A_ENVOYER
    src = tmp_path / "src" / "nextcloud"
    src.mkdir(parents=True)
    vieux = src / "vieux.gsbackup"
    vieux.write_text("1")
    os.utime(vieux, (time.time() - 40 * 86400,) * 2)
    cmd = build_push_cmd(_cible(retention_jours=30), [src.as_posix()])
    # rsync ne doit même pas être lancé : un faux rsync qui réussirait.
    cmd = cmd.replace("| rsync -e", "| true rsync -e", 1)
    res = subprocess.run([_SH, "-c", cmd], capture_output=True, text=True)
    assert res.returncode == CODE_RIEN_A_ENVOYER
    assert "Rien à envoyer" in res.stderr


def test_fenetre_d_envoi_bornee_par_la_retention_posee_sur_b():
    """F7 : la fenêtre d'envoi ne dépasse jamais la purge réellement posée."""
    from core.backup_distant import _retention, phrase_retention_a_reposer
    assert _retention({"backup_remote_retention_jours": 60}) == 60
    config = {"backup_remote_retention_jours": 60, "backup_remote_retention_posee": 30}
    assert _retention(config) == 30
    assert "30 jours" in phrase_retention_a_reposer(config)
    config = {"backup_remote_retention_jours": 10, "backup_remote_retention_posee": 30}
    assert _retention(config) == 10
    assert phrase_retention_a_reposer(config)
    assert phrase_retention_a_reposer(
        {"backup_remote_retention_jours": 30, "backup_remote_retention_posee": 30}) == ""
    assert phrase_retention_a_reposer({"backup_remote_retention_jours": 30}) == ""


# ── Relecture sécurité du 21/12/2026 : dossier de réception borné ─────────────
# Le script fait `chown backupdrop` sur ce dossier : un dossier personnel ou
# système permettrait de déposer un authorized_keys et de sortir de rrsync.
def test_dossier_distant_refuse_dossiers_personnels_et_trop_larges():
    import pytest

    for chemin in (
        "/home/backupdrop", "/home/yannis", "/home", "/root", "/root/copies",
        "/srv", "/mnt", "/var", "/var/www/copies", "/var/lib/copies", "/bin/x",
    ):
        with pytest.raises(ValueError):
            normaliser_dossier_distant(chemin)


def test_dossier_distant_accepte_sous_dossiers_dedies():
    for chemin in (
        "/srv/sauvegardes-recues", "/mnt/disque/archives", "/backup",
        "/home/yannis/sauvegardes", "/var/backups-recues",
    ):
        assert normaliser_dossier_distant(chemin) == chemin


def _corps_script(dossier: str) -> str:
    import shlex

    cmd = construire_script_compte_distant(
        "backupdrop", dossier, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI test backup-distant", 30)
    return shlex.split(cmd)[3]


def test_script_compte_garde_avant_chown():
    corps = _corps_script("/srv/sauvegardes-recues")
    garde = corps.index("getent passwd")
    proprietaire = corps.index("stat -c %U")
    chown = corps.index("mkdir -p /srv/sauvegardes-recues && chown")
    traversee = corps.index("chmod o+x /srv")
    assert garde < proprietaire < chown < traversee


def _rejouer_gardes(tmp_path, dossier: str, homes: list[str], proprietaire: str) -> int:
    """Rejoue les deux gardes du script avec de faux `getent` et `stat`."""
    import os
    import subprocess

    # Script fabriqué pour un dossier acceptable, puis rejoué sur `dossier`
    # (dossier temporaire du test, sous /tmp, que la validation refuserait).
    corps = _corps_script("/srv/copies-test")
    debut = corps.index("if getent passwd")
    fin = corps.index("mkdir -p ")
    gardes = corps[debut:fin].replace("/srv/copies-test", dossier)
    outils = tmp_path / "bin"
    outils.mkdir()
    lignes = "".join(f"compte{i}:x:{1000 + i}:{1000 + i}::{h}:/bin/sh\\n"
                     for i, h in enumerate(homes))
    (outils / "getent").write_text(f'#!/bin/sh\nprintf "{lignes}"\n')
    (outils / "stat").write_text(f"#!/bin/sh\necho {proprietaire}\n")
    for f in outils.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{outils}:{os.environ['PATH']}")
    return subprocess.run(["sh", "-c", gardes + "exit 0\n"], env=env,
                          capture_output=True, text=True).returncode


def test_script_compte_gardes_serveur(tmp_path):
    import shutil

    import pytest

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents")
    # Dossier dont un compte système a son dossier personnel en dessous.
    d = tmp_path / "copies"
    assert _rejouer_gardes(tmp_path, d.as_posix(), [f"{d.as_posix()}/www"], "root") == 1


def test_script_compte_gardes_serveur_proprietaire(tmp_path):
    import shutil

    import pytest

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents")
    d = tmp_path / "copies"
    d.mkdir()
    assert _rejouer_gardes(tmp_path, d.as_posix(), ["/home/yannis"], "yannis") == 1


def test_script_compte_gardes_serveur_laisse_passer(tmp_path):
    import shutil

    import pytest

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents")
    d = tmp_path / "copies"
    d.mkdir()
    assert _rejouer_gardes(tmp_path, d.as_posix(), ["/home/yannis"], "root") == 0
