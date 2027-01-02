"""tests/test_base_saine.py — invariants du parcours « Base saine » (brique 13).

Tests de DONNÉES (aucun Qt). Les garde-fous globaux de la brique 12 (un seul sudo
par commande, aucune commande interdite, complétude fake) couvrent déjà ce parcours
via `tests/test_parcours.py`. Ici on **verrouille les invariants de sûreté** propres
à la base saine : quiconque réordonne le parcours casse ces tests.
"""
from __future__ import annotations

import re
import shlex

from PySide6.QtCore import QCoreApplication

from core.parcours import charger_parcours

# `DeroulementParcours` (utilisé plus bas, déroulement complet en fake) est un
# QObject : une instance de QCoreApplication doit exister, comme dans
# `tests/test_parcours.py` — défensif, pour que ce fichier reste indépendant de
# l'ordre de collecte de pytest et s'exécute correctement même seul.
_app = QCoreApplication.instance() or QCoreApplication([])

_charge = charger_parcours("base_saine")
assert _charge is not None, "le parcours base_saine doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


def _index_dans(commandes, motif) -> int:
    for i, shell in enumerate(commandes):
        if re.search(motif, shell):
            return i
    return -1


# ============================================================================
#                     STRUCTURE GÉNÉRALE DU PARCOURS
# ============================================================================
# Chapitre optionnel « Déverrouiller le disque chiffré à distance » (brique 45),
# placé avant `bilan`, qui reste la toute dernière étape (12/10/2026).
_CHAPITRE_DROPBEAR = (
    "dropbear_intro", "dropbear_installer", "dropbear_reseau", "dropbear_mac",
    "dropbear_port", "dropbear_cle", "dropbear_initramfs", "dropbear_essai",
)


def test_les_vingt_et_une_etapes_attendues():
    # `brancher_appli` (06/12/2026) recopie la connexion dans les Réglages.
    attendues = [
        "installer_ubuntu", "premiere_connexion", "mises_a_jour", "desactiver_veille",
        "fuseau_horaire", "cle_ssh", "durcir_sshd", "pare_feu", "fail2ban",
        "maj_auto", "rotation_journal",
    ] + list(_CHAPITRE_DROPBEAR) + ["brancher_appli", "bilan"]
    assert [e.etape_id for e in PARCOURS.etapes] == attendues


def test_bornes_manuelles():
    assert _ETAPES["installer_ubuntu"].type == "manuelle"
    assert _ETAPES["premiere_connexion"].type == "manuelle"
    assert _ETAPES["bilan"].type == "manuelle"
    # Chapitre dropbear (brique 45) : les deux étapes sans commande serveur.
    assert _ETAPES["dropbear_intro"].type == "manuelle"
    assert _ETAPES["dropbear_essai"].type == "manuelle"


# ============================================================================
#          INVARIANT N°1 : NE JAMAIS SE COUPER L'ACCÈS (ORDRE)
# ============================================================================
def test_durcir_sshd_requiert_la_cle_et_est_sensible():
    etape = _ETAPES["durcir_sshd"]
    assert "cle_ssh" in etape.requiert
    assert etape.sensible is True


def test_durcir_sshd_bilan_rappelle_la_parade():
    """Brique 66 : couper le mot de passe fait de la clé le SEUL accès — le
    bilan (qui surgit en popup sur une réussite fraîche) doit le dire et
    pointer les deux parades + la fiche `perte_du_pc`."""
    bilan = _ETAPES["durcir_sshd"].bilan
    assert "seul accès" in bilan.lower() or "SEUL accès" in bilan
    assert "clé de secours" in bilan
    assert "Ajouter une clé" in bilan
    assert "(fiche:perte_du_pc)" in bilan


def test_cle_ssh_precede_durcir_sshd():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert ids.index("cle_ssh") < ids.index("durcir_sshd")


def test_pare_feu_allow_avant_enable():
    commandes = _shells(_ETAPES["pare_feu"])
    i_allow = _index_dans(commandes, r"ufw allow")
    i_enable = _index_dans(commandes, r"ufw .*enable")
    assert i_allow != -1 and i_enable != -1
    assert i_allow < i_enable


def test_pare_feu_autorise_le_port_ou_sshd_ecoute():
    """Revue du 10/11/2026 : `ufw allow OpenSSH` n'ouvrait que le 22. Un SSH
    déplacé sur un autre port était fermé par `ufw --force enable`. La règle
    suit désormais la configuration effective de sshd (`sshd -T`) et le port de
    la connexion en cours, lu AVANT sudo (relecture du 15/11/2026)."""
    allow = _shells(_ETAPES["pare_feu"])[0]
    assert "OpenSSH" not in allow
    assert "sshd -T" in allow and 'ufw allow "$p/tcp"' in allow
    assert allow.startswith("sudo sh -c ") and allow.count("sudo") == 1
    # Le port de la connexion est développé hors de sudo, transmis en $1.
    assert allow.endswith(' sh "${SSH_CONNECTION##* }"')


def _faux_outils(tmp_path, sortie_sshd: str):
    """Faux `sshd` (sortie donnée) et faux `ufw` (journalise ses arguments)."""
    import os

    journal = tmp_path / "ufw.log"
    (tmp_path / "sshd").write_text(f"#!/bin/sh\nprintf '{sortie_sshd}'\n")
    (tmp_path / "ufw").write_text(f'#!/bin/sh\necho "$@" >> {journal}\n')
    for nom in ("sshd", "ufw"):
        os.chmod(tmp_path / nom, 0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}")
    return journal, env


def test_script_pare_feu_lit_les_ports_de_sshd(tmp_path):
    """Le script tourne vraiment (sh + awk) avec un faux `sshd` et un faux `ufw`."""
    import shutil
    import subprocess

    import pytest

    from parcours.base_saine import _SCRIPT_UFW_SSH

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents (Windows)")

    def lancer(sortie_sshd, port_connexion=""):
        journal, env = _faux_outils(tmp_path, sortie_sshd)
        if journal.exists():
            journal.unlink()
        res = subprocess.run(["sh", "-c", _SCRIPT_UFW_SSH, "sh", port_connexion],
                             env=env, capture_output=True, text=True)
        regles = sorted(journal.read_text().split("\n")[:-1]) if journal.exists() else []
        return res.returncode, regles

    # Deux ports déclarés (sortie réelle de `sshd -T` : une ligne par adresse).
    code, regles = lancer(
        "port 2200\\nport 22\\nlistenaddress [::]:2200\\nlistenaddress 0.0.0.0:2200\\n"
        "listenaddress [::]:22\\nlistenaddress 0.0.0.0:22\\nx11forwarding no\\n", "22")
    assert code == 0 and regles == sorted(["allow 2200/tcp", "allow 22/tcp"])

    # `ListenAddress 0.0.0.0:2222` : sshd -T dit « port 22 » mais n'écoute que
    # sur 2222 (vérifié avec un vrai sshd) → seul 2222 est ouvert.
    code, regles = lancer("port 22\\nlistenaddress 0.0.0.0:2222\\n")
    assert code == 0 and regles == ["allow 2222/tcp"]

    # sshd muet : le port de la connexion en cours suffit.
    code, regles = lancer("", "2222")
    assert code == 0 and regles == ["allow 2222/tcp"]

    # Rien du tout (ou un port illisible) : échec, AUCUNE règle, plus de repli sur 22.
    for port in ("", "abc"):
        code, regles = lancer("", port)
        assert code != 0 and regles == []


def test_fail2ban_surveille_les_memes_ports_que_le_pare_feu(tmp_path):
    """Relecture du 15/11/2026 : la jail `sshd` de fail2ban visait `ssh` (22
    seul). Un fichier de `jail.d` lui donne les ports calculés comme pour ufw."""
    import shutil
    import subprocess

    import pytest

    from parcours.base_saine import (
        _CALCUL_PORTS_SSH, _FICHIER_PORTS_FAIL2BAN, _SCRIPT_PORTS_FAIL2BAN, _SCRIPT_UFW_SSH,
    )

    shells = _shells(_ETAPES["fail2ban"])
    ports = [c for c in shells if _FICHIER_PORTS_FAIL2BAN in c]
    assert len(ports) == 1 and ports[0].count("sudo") == 1
    # Avant le démarrage du service, après jail.local.
    assert shells.index(ports[0]) < next(i for i, c in enumerate(shells) if "enable --now" in c)
    assert _SCRIPT_UFW_SSH.startswith(_CALCUL_PORTS_SSH)
    assert _SCRIPT_PORTS_FAIL2BAN.startswith(_CALCUL_PORTS_SSH)

    if shutil.which("sh") is None or shutil.which("awk") is None:
        pytest.skip("sh/awk absents (Windows)")
    cible = tmp_path / "gestionnaire-ssh.local"
    script = _SCRIPT_PORTS_FAIL2BAN.replace(_FICHIER_PORTS_FAIL2BAN, str(cible))
    _journal, env = _faux_outils(tmp_path, "listenaddress 0.0.0.0:2222\\n")
    subprocess.run(["sh", "-c", script, "sh", "22"], check=True, env=env)
    lignes = cible.read_text().splitlines()
    assert lignes[1:] == ["[sshd]", "port = 22,2222"]


def test_durcir_sshd_est_optionnelle_et_explique_le_pour_et_le_contre():
    """Choix de l'utilisateur (10/11/2026) : « n'accepter plus que les clés »
    devient optionnelle, mais reste proposée par « Enchaîner » (pas de
    `condition`, rien ne la saute d'office). Le texte doit donner l'intérêt
    ET l'inconvénient."""
    etape = _ETAPES["durcir_sshd"]
    assert etape.optionnelle is True
    assert etape.condition is None
    assert "### L'intérêt" in etape.explication
    assert "### L'inconvénient" in etape.explication


def test_cle_ssh_cherche_la_cle_de_ce_pc_pas_le_commentaire():
    """Revue du 10/11/2026 : `grep -q gestionnaire-serveur` passait avec la clé
    d'un AUTRE PC (toutes portent ce commentaire). Le check cherche la clé
    publique de CE PC, en chaîne fixe."""
    check = _ETAPES["cle_ssh"].check
    assert "gestionnaire-serveur" not in check
    assert "__CLE_PC__" in check and "grep -qF" in check


def test_jeton_cle_pc_par_defaut_ne_correspond_a_aucune_cle():
    """Sans clé sur ce PC, le check doit répondre « à faire »."""
    from core.parcours import VALEUR_SANS_CLE_PC, substituer_jetons

    moteur = DeroulementParcours(
        PARCOURS, _SshSync(FakeParcoursSsh(FAKE_ETAT, FAKE_CHECKS)), _ConfigMinimale(),
        user="yannis", host="192.168.1.50", demander_sudo=lambda: "x",
    )
    check = substituer_jetons(_ETAPES["cle_ssh"].check, moteur._jetons("cle_ssh"))
    assert VALEUR_SANS_CLE_PC in check
    lignes = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc gestionnaire-serveur\n"
    assert VALEUR_SANS_CLE_PC not in lignes
    moteur.definir_jeton("__CLE_PC__", "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc")
    check = substituer_jetons(_ETAPES["cle_ssh"].check, moteur._jetons("cle_ssh"))
    assert "'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc'" in check


def test_dropbear_ne_conseille_plus_de_rediriger_le_port():
    """Revue du 10/11/2026 : depuis l'extérieur, un VPN qui ne dépend pas du
    serveur, jamais une redirection du port de dropbear sur la box."""
    for etape in PARCOURS.etapes:
        if not etape.etape_id.startswith("dropbear"):
            continue
        texte = " ".join((etape.essentiel, etape.explication, etape.aller_plus_loin,
                          etape.aide_echec, etape.bilan)).lower()
        assert "ajoutez aussi dans la box un renvoi" not in texte
        assert "il faut régler : une [redirection" not in texte
    assert "ne tourne pas sur ce" in _ETAPES["dropbear_port"].aller_plus_loin


def test_sshd_t_avant_reload():
    commandes = _shells(_ETAPES["durcir_sshd"])
    i_test = _index_dans(commandes, r"\bsshd -t\b")
    i_reload = _index_dans(commandes, r"systemctl reload ssh")
    assert i_test != -1 and i_reload != -1
    assert i_test < i_reload


def test_dropin_coupe_mot_de_passe_et_root():
    bloc = "\n".join(_shells(_ETAPES["durcir_sshd"]))
    assert "PasswordAuthentication no" in bloc
    assert "PermitRootLogin no" in bloc
    # Écrit dans le shell root lancé par sudo, sans pipe qui volerait stdin à `sudo -S`.
    assert "sudo sh -c" in bloc
    assert "/etc/ssh/sshd_config.d/10-gestionnaire.conf" in bloc


# ============================================================================
#                    CONDITIONS (BUREAU / NON-ROOT)
# ============================================================================
def test_veille_conditionnee_au_bureau():
    assert "graphical" in (_ETAPES["desactiver_veille"].condition or "")


def test_durcir_sshd_teste_root_dans_la_commande_pas_dans_une_condition():
    """Corrigé le 16/08/2026 : une `condition` sautait TOUTE l'étape sur un compte
    déjà root — y compris le `PasswordAuthentication no`, pourtant sans danger
    dans ce cas. Le geste s'exécute donc toujours ; c'est le SCRIPT qui décide,
    à l'exécution, quelle ligne écrire (voir `_SCRIPT_DURCIR_SSHD`)."""
    etape = _ETAPES["durcir_sshd"]
    assert etape.condition is None
    commande = _shells(etape)[0]
    assert "id -un" in commande and "root" in commande


# ============================================================================
#                 CLÉ SSH : ÉTAPE SPÉCIALE, PAS DE SECRET
# ============================================================================
def test_cle_ssh_est_speciale():
    etape = _ETAPES["cle_ssh"]
    assert etape.type == "speciale"
    assert etape.action_id == "installer_cle_ssh"
    assert "authorized_keys" in (etape.check or "")


def test_aucun_secret_ni_alea_dans_le_parcours():
    """Pas de `__ALEA__` ici (pas de mot de passe généré), ni de secret en clair."""
    for etape in PARCOURS.etapes:
        blob = " ".join(_shells(etape) + [etape.check or "", etape.condition or "",
                                          etape.verification or ""])
        assert "__ALEA__" not in blob
        assert "password" not in blob.lower() or "passwordauthentication" in blob.lower()


# ============================================================================
#                        COHÉRENCE DU FAKE À ÉTAT
# ============================================================================
def test_marqueurs_fake_apparies():
    """Chaque marqueur gardé par un check (FAKE_CHECKS) est posé (FAKE_ETAT ou action)."""
    # cle_ok (étape 6) et dropbear_cle_ok (étape 16, brique 45) sont posés par leur
    # action spéciale respective, jamais par une entrée FAKE_ETAT (aucune commande
    # serveur n'est exécutée en --fake pour ces deux étapes).
    poses = {m for _rx, m in FAKE_ETAT} | {"cle_ok", "dropbear_cle_ok"}
    gardes = {m for _rx, m in FAKE_CHECKS}
    assert gardes <= poses, f"marqueurs gardés jamais posés : {gardes - poses}"


# ============================================================================
#     CHAPITRE OPTIONNEL — DÉVERROUILLER LE DISQUE CHIFFRÉ À DISTANCE (45)
# ============================================================================
# Les garde-fous globaux de la brique 12 (un seul sudo/commande, complétude
# fake, `legende` sur une ligne, liens lexique valides) s'appliquent déjà
# automatiquement à ce chapitre via `tests/test_parcours.py` (paramétré sur
# TOUS les parcours chargés). `test_aucune_commande_interdite`, dans ce même
# fichier, couvre aussi déjà `docker system prune`/`volume prune`/`rm -r`/
# `mkfs`/`dd` — mais PAS `reboot`/`shutdown`/`poweroff`, propres à ce chapitre
# (cf. `test_aucune_commande_ni_texte_ne_redemarre_ni_ne_formate` plus bas).
def test_chapitre_dropbear_optionnel_et_conditionne_partout():
    """Chaque étape du chapitre a `optionnelle=True` et une `condition` non vide."""
    for eid in _CHAPITRE_DROPBEAR:
        etape = _ETAPES[eid]
        assert etape.optionnelle is True, f"{eid} doit être optionnelle"
        assert (etape.condition or "").strip(), f"{eid} doit avoir une condition"


def test_chapitre_dropbear_condition_est_la_racine_chiffree():
    """Même condition partout : « racine chiffrée ? », celle de la brique 44."""
    from core.redemarrage import CONDITION_RACINE_CHIFFREE

    for eid in _CHAPITRE_DROPBEAR:
        assert _ETAPES[eid].condition == CONDITION_RACINE_CHIFFREE, eid


def test_dropbear_cle_est_speciale_et_requiert_la_cle_ssh():
    etape = _ETAPES["dropbear_cle"]
    assert etape.type == "speciale"
    assert etape.action_id == "poser_cle_dropbear"
    assert "cle_ssh" in etape.requiert


def test_dropbear_initramfs_sans_fenetre():
    # Ubuntu reconstruit l'initramfs à chaque noyau : le risque est au
    # redémarrage, que l'étape « Faire l'essai » couvre (02/01/2027).
    assert _ETAPES["dropbear_initramfs"].sensible is False


def test_etapes_qui_peuvent_couper_l_acces_gardent_leur_fenetre():
    for eid in ("durcir_sshd", "pare_feu", "dropbear_reseau"):
        assert _ETAPES[eid].sensible is True, eid
        assert _ETAPES[eid].consequence and _ETAPES[eid].retour, eid


def test_aucune_commande_ni_texte_ne_redemarre_ni_ne_formate():
    """Ni reboot/shutdown/poweroff, ni mkfs/dd/rm -r : le parcours ne redémarre
    jamais (l'« essai » renvoie vers Santé → Redémarrer le serveur, brique 44)."""
    motifs = [r"\breboot\b", r"\bshutdown\b", r"\bpoweroff\b", r"\bmkfs\b", r"\bdd ", r"\brm -r\b"]
    for eid in _CHAPITRE_DROPBEAR:
        etape = _ETAPES[eid]
        textes = list(_shells(etape)) + [
            etape.check or "", etape.condition or "", etape.verification or "",
            etape.explication or "", etape.essentiel or "", etape.aller_plus_loin or "",
            etape.aide_echec or "", etape.bilan or "",
        ]
        for bloc in etape.blocs:
            textes += [bloc.titre, bloc.destination, bloc.contenu, bloc.explication]
        for texte in textes:
            for motif in motifs:
                assert not re.search(motif, texte), (
                    f"{eid} : motif interdit « {motif} » trouvé dans « {texte} »"
                )


def test_termes_lexique_dropbear_et_initramfs_existent():
    """Le test anti-lien-mort (brique 35, tests/test_lexique.py) l'impose déjà —
    ceinture et bretelles, avec un message d'échec plus direct que ce chapitre."""
    from parcours.lexique import LEXIQUE
    assert "dropbear" in LEXIQUE
    assert "initramfs" in LEXIQUE


def test_dropbear_port_ecrit_le_port_choisi():
    from parcours.base_saine import PORT_DROPBEAR
    commande = _shells(_ETAPES["dropbear_port"])[0]
    assert f'-p {PORT_DROPBEAR}' in commande
    assert "sudo sh -c" in commande          # un seul sudo, comme durcir_sshd/fail2ban/maj_auto
    assert "| sudo" not in commande          # jamais de pipe vers sudo -S


def test_dropbear_installer_verifie_avec_dpkg_query():
    etape = _ETAPES["dropbear_installer"]
    assert "dropbear-initramfs" in (etape.check or "")
    assert etape.check == etape.verification


def test_dropbear_cle_verifie_les_deux_emplacements_connus():
    """Chemins dropbear ambigus selon la version (cf. `core.redemarrage`) : le
    check teste les DEUX emplacements connus, comme `build_detect_dropbear_cmd`."""
    check = _ETAPES["dropbear_cle"].check or ""
    assert "/etc/dropbear/initramfs/authorized_keys" in check
    assert "/etc/dropbear-initramfs/authorized_keys" in check


def test_dropbear_initramfs_na_pas_de_check_documente():
    """Choix délibéré (spec brique 45) : pas de test fiable d'idempotence pour
    `update-initramfs -u` (un ancien réglage pourrait être embarqué). L'étape
    reste donc rejouable — jamais faussement « déjà faite »."""
    etape = _ETAPES["dropbear_initramfs"]
    assert etape.check is None
    assert etape.verification is None
    assert "update-initramfs -u" in _shells(etape)[0]


# ============================================================================
#      LE DÉPÔT DE LA CLÉ DROPBEAR (action de la page) — QUOTAGE ET SUDO
# ============================================================================
# `construire_depot_cle_dropbear` est une fonction PURE de `modules/installation.py`
# (aucun widget instancié à l'import — même précédent que
# `construire_depot_cle_tunnel`, testé dans tests/test_postgresql_tunnel.py).
from modules.installation import construire_depot_cle_dropbear, restreindre_cle_dropbear  # noqa: E402


def test_depot_cle_dropbear_ajoute_sans_ecraser_et_ferme_les_droits():
    commande = construire_depot_cle_dropbear("ssh-ed25519 AAAAdemo gestionnaire-serveur")
    assert ">> /etc/dropbear/initramfs/authorized_keys" in commande
    assert "> /etc/dropbear/initramfs/authorized_keys" not in commande.replace(
        ">> /etc/dropbear/initramfs/authorized_keys", ""
    )
    assert "chmod 600" in commande


def test_depot_cle_dropbear_un_seul_sudo_cle_en_argument_jamais_stdin():
    commande = construire_depot_cle_dropbear("ssh-ed25519 AAAAdemo gestionnaire-serveur")
    assert len(re.findall(r"\bsudo\b", commande)) == 1
    assert commande.startswith("sudo sh -c ")
    assert "AAAAdemo" in commande            # la clé PUBLIQUE est bien en argument…
    assert "| sudo" not in commande          # …jamais un pipe qui volerait stdin à `sudo -S`


def test_depot_cle_dropbear_resiste_a_une_cle_avec_apostrophe():
    """Ceinture : un commentaire de clé porteur d'une apostrophe ne doit pas
    casser le quotage (même risque que `construire_depot_cle_tunnel`)."""
    ligne = "ssh-ed25519 AAAAdemo poste d'Alice"
    commande = construire_depot_cle_dropbear(ligne)
    # Rejoue les deux niveaux de shell (sudo sh -c '...' puis printf '%s\n' '...')
    # et vérifie que la ligne ressort intacte, apostrophe comprise.
    morceaux = shlex.split(commande)
    assert morceaux[:3] == ["sudo", "sh", "-c"]
    args = shlex.split(morceaux[3])
    debut = args.index("printf")
    assert args[debut + 1 : debut + 3] == ["%s\\n", restreindre_cle_dropbear(ligne)]


def test_depot_cle_dropbear_restreint_au_deverrouillage():
    """Relecture sécurité (F10) : la clé ne sert qu'à `cryptroot-unlock`, et
    la ligne reste lisible par l'analyse des clés autorisées (empreinte)."""
    from core.cles_ssh import decouper_ligne

    ligne = restreindre_cle_dropbear("ssh-ed25519 AAAAdemo gestionnaire-serveur")
    assert ligne.startswith("no-port-forwarding,no-agent-forwarding,no-X11-forwarding,")
    assert 'command="/bin/cryptroot-unlock" ssh-ed25519 AAAAdemo' in ligne
    options, type_cle, blob, commentaire = decouper_ligne(ligne)
    assert type_cle == "ssh-ed25519" and blob == "AAAAdemo"
    assert "cryptroot-unlock" in options and commentaire == "gestionnaire-serveur"
    # Une ligne portant déjà des options n'est pas retouchée.
    deja = 'from="10.0.0.1" ssh-ed25519 AAAAdemo x'
    assert restreindre_cle_dropbear(deja) == deja


# ============================================================================
#     DÉROULEMENT COMPLET DU PARCOURS (avec le chapitre) CONTRE LE FAKE À ÉTAT
# ============================================================================
# Même construction que `tests/test_postgresql_tunnel.py` : un double `run_async`
# SYNCHRONE (pas de boucle Qt à pomper) autour du vrai `FakeParcoursSsh`, et des
# actions spéciales réduites à ce qu'elles font en --fake (aucune commande
# serveur, juste la pose du marqueur — voir `_action_installer_cle_ssh` et
# `_action_poser_cle_dropbear` dans `modules/installation.py`).
from core.parcours import DeroulementParcours, Etat, est_en_place  # noqa: E402
from core.parcours_fake import FakeParcoursSsh  # noqa: E402
from conftest import stream_synchrone  # noqa: E402


class _SshSync:
    def __init__(self, fake):
        self._fake = fake

    def run(self, cmd, timeout=60, input_data=None):
        return self._fake.run(cmd, timeout, input_data)

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        on_done(self.run(cmd, timeout, input_data))

    def stream(self, cmd, input_data=None, interactif=False):
        resultat = self.run(cmd, input_data=input_data)
        return stream_synchrone(resultat.stdout, resultat.stderr, resultat.exit_code)

    def poser_marqueur(self, nom):
        self._fake.poser_marqueur(nom)


class _ConfigMinimale:
    def get(self, cle, defaut=None):
        return {"stacks_dir": "/opt/stacks", "backup_dir": "/srv/backups"}.get(cle, defaut)


def _derouler_base_saine():
    ssh = _SshSync(FakeParcoursSsh(FAKE_ETAT, FAKE_CHECKS))
    moteur = DeroulementParcours(
        PARCOURS, ssh, _ConfigMinimale(), user="yannis", host="192.168.1.50",
        actions={
            "installer_cle_ssh": lambda m, e: (
                ssh.poser_marqueur("cle_ok"), m.marquer_reussie(e.etape_id)),
            "poser_cle_dropbear": lambda m, e: (
                ssh.poser_marqueur("dropbear_cle_ok"), m.marquer_reussie(e.etape_id)),
            # Effet local seulement (Réglages du PC) : rien à simuler côté serveur.
            "brancher_appli": lambda m, e: m.marquer_reussie(e.etape_id),
        },
        demander_sudo=lambda: "mot-de-passe",
    )
    for etape in PARCOURS.etapes:
        if etape.type == "manuelle":
            moteur.cocher_manuelle(etape.etape_id)
        else:
            moteur.executer(etape.etape_id)
    return moteur


def test_le_parcours_entier_se_deroule_en_fake_chapitre_dropbear_compris():
    """Chaque commande a sa réponse ET chaque vérification passe : rien ne rougit
    — y compris les 8 étapes du chapitre 45, pleinement CONCERNÉES puisque la
    condition (racine chiffrée) est fixée à vraie dans le scénario fake."""
    moteur = _derouler_base_saine()
    for etape in PARCOURS.etapes:
        assert est_en_place(moteur.etat(etape.etape_id)), (
            f"{etape.etape_id} : {moteur.etat(etape.etape_id).value}"
        )


def test_relancer_le_chapitre_dropbear_ne_refait_rien_sauf_linitramfs():
    """Idempotence, deuxième passage : DEJA_FAIT pour les étapes à check — SAUF
    `dropbear_initramfs`, qui n'en a délibérément pas (voir
    `test_dropbear_initramfs_na_pas_de_check_documente`), et `dropbear_mac`, une
    simple lecture sans état à vérifier (aucune écriture, cf. son essentiel) —
    toutes deux restent donc « à faire » même après avoir réussi une première
    fois."""
    moteur = _derouler_base_saine()
    moteur.verifier_tout()
    for eid in _CHAPITRE_DROPBEAR:
        etape = _ETAPES[eid]
        if etape.type == "manuelle":
            continue
        if eid in ("dropbear_initramfs", "dropbear_mac"):
            assert moteur.etat(eid) == Etat.A_FAIRE, eid
            continue
        assert moteur.etat(eid) == Etat.DEJA_FAIT, eid


def test_chapitre_dropbear_non_concerne_sur_disque_en_clair():
    """Condition fausse (racine NON chiffrée) → chaque étape « non concernée »,
    et aucune commande du chapitre n'est jamais réellement posée en marqueur.

    La condition partagée (`CONDITION_RACINE_CHIFFREE`) est normalement fixée à
    VRAIE par une fixture globale (partagée avec la brique 44, jamais dupliquée
    dans ce parcours — voir `FAKE_CHECKS` plus haut) : ce parcours n'a lui-même
    AUCUNE entrée pour ce texte. Pour simuler ici l'inverse (disque EN CLAIR)
    sans toucher à cette fixture partagée ni à la vraie `FAKE_CHECKS`, on
    fabrique un `FakeParcoursSsh` avec un check ADDITIONNEL, propre à ce test,
    associé à un marqueur qui ne sera jamais posé : `FakeParcoursSsh.run`
    l'intercepte donc AVANT même de consulter les fixtures globales (c'est le
    même mécanisme que `FAKE_CHECKS`, juste construit ici plutôt que dans
    `base_saine.py`) et répond « absent » → exit 1 → NON_CONCERNEE, exactement
    comme un vrai disque non chiffré le ferait.
    """
    fake_checks_disque_clair = [(r"^lsblk -snlo TYPE .*grep -qx crypt$", "jamais_pose")] + list(FAKE_CHECKS)
    fake = FakeParcoursSsh(FAKE_ETAT, fake_checks_disque_clair)
    ssh = _SshSync(fake)

    moteur = DeroulementParcours(
        PARCOURS, ssh, _ConfigMinimale(), user="yannis", host="192.168.1.50",
        actions={
            "installer_cle_ssh": lambda m, e: (
                ssh.poser_marqueur("cle_ok"), m.marquer_reussie(e.etape_id)),
            "poser_cle_dropbear": lambda m, e: (
                ssh.poser_marqueur("dropbear_cle_ok"), m.marquer_reussie(e.etape_id)),
        },
        demander_sudo=lambda: "mot-de-passe",
    )
    for eid in _CHAPITRE_DROPBEAR:
        # `verifier()`, pas `executer()` : ce dernier retourne immédiatement, SANS
        # même regarder la condition, pour toute étape `type="manuelle"` (c'est
        # `cocher_manuelle` qui la fait progresser normalement — voir
        # `DeroulementParcours.executer`). `verifier()` évalue la condition quel
        # que soit le type dès qu'une `condition` est présente, ce qui est
        # justement ce qu'on veut vérifier ici pour les 7 étapes du chapitre.
        moteur.verifier(eid)
        assert moteur.etat(eid) == Etat.NON_CONCERNEE, eid

    # Aucune commande du chapitre (paquet, port, clé, initramfs) n'a réellement
    # tourné : les marqueurs d'action du chapitre sont donc tous restés absents.
    assert fake.marqueurs().isdisjoint(
        {"dropbear_installe", "dropbear_port_ok", "dropbear_cle_ok", "dropbear_initramfs_ok"}
    )


# ============================================================================
# Adresse fixée dans l'initramfs (étape dropbear_reseau) — retour du 11/11/2026
# ============================================================================
# Le serveur portait encore l'adresse de l'installation (192.168.3.47, route
# vers 192.168.3.1 sans métrique, donc PRIORITAIRE) à côté de celle de la box
# (192.168.1.57) : l'ancienne commande prenait « la première » et refixait
# l'adresse morte. Ces tests rejouent le script avec un faux `ip`.
import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

import parcours.base_saine as _bs  # noqa: E402

_SH = shutil.which("dash") or shutil.which("sh")
_sans_sh = pytest.mark.skipif(
    os.name == "nt" or _SH is None, reason="shell POSIX requis (Linux)"
)

# Faux `ip` : deux adresses et deux routes par défaut sur enp2s0, plus un
# VPN wg0 sans passerelle dans la table principale.
_FAUX_IP = r"""#!/bin/sh
case "$*" in
"-4 -o addr show to 192.168.1.57/32") echo '2: enp2s0    inet 192.168.1.57/24 metric 100 brd 192.168.1.255 scope global dynamic enp2s0\  valid_lft 1';;
"-4 -o addr show to 10.8.0.2/32") echo '5: wg0    inet 10.8.0.2/24 scope global wg0\  valid_lft forever';;
"-4 -o addr show to "*) ;;
"-4 route show default dev enp2s0") printf 'default via 192.168.3.1 proto static\ndefault via 192.168.1.254 proto dhcp src 192.168.1.57 metric 100\n';;
"-4 route show default dev wg0") ;;
"-4 -o addr show dev enp2s0 scope global") printf '2: enp2s0    inet 192.168.3.47/24 brd 192.168.3.255 scope global enp2s0\\  valid_lft forever\n2: enp2s0    inet 192.168.1.57/24 metric 100 scope global dynamic enp2s0\\  valid_lft 1\n';;
*) echo "ip inattendu: $*" >&2; exit 2;;
esac
"""
_CONNEXION_LAN = "192.168.1.10 50000 192.168.1.57 22"
_ANCIENNE = "MODULES=most\nIP=192.168.3.47::192.168.3.1:255.255.255.0::enp2s0:none\n"
_ATTENDUE = "IP=192.168.1.57::192.168.1.254:255.255.255.0::enp2s0:none"


def _rejouer(tmp_path, cmd, connexion, contenu):
    """Rejoue le script de `sudo sh -c '…'` sans sudo, fichier dans tmp_path."""
    jetons = shlex.split(cmd)
    # Forme attendue : sudo sh -c '<script>' gestionnaire "$SSH_CONNECTION"
    assert jetons[:3] == ["sudo", "sh", "-c"]
    assert jetons[4:] == ["gestionnaire", "$SSH_CONNECTION"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    faux = bin_dir / "ip"
    faux.write_text(_FAUX_IP, encoding="utf-8")
    faux.chmod(0o755)
    conf = tmp_path / "initramfs.conf"
    if contenu is not None:
        conf.write_text(contenu, encoding="utf-8")
    script = jetons[3].replace(_bs._INITRAMFS_CONF, str(conf))
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
    res = subprocess.run([_SH, "-c", script, "gestionnaire", connexion],
                         capture_output=True, text=True, env=env, timeout=20)
    texte = conf.read_text(encoding="utf-8") if conf.exists() else None
    return res.returncode, res.stdout + res.stderr, texte


def test_adresse_initramfs_vient_de_la_connexion_ssh():
    """Check et commande lisent `$SSH_CONNECTION` étendu AVANT sudo (sudo le vide)."""
    for cmd in (_bs._CHECK_DROPBEAR_IP, _bs._COMMANDE_DROPBEAR_IP):
        assert cmd.startswith("sudo sh -c ")
        assert cmd.endswith(' gestionnaire "$SSH_CONNECTION"')
        assert cmd.count("sudo") == 1
        # L'ancienne lecture « première route par défaut » a disparu.
        assert "ip -4 route show default | head" not in cmd


@_sans_sh
def test_ancienne_adresse_detectee_puis_reparee(tmp_path):
    code, _, _ = _rejouer(tmp_path, _bs._CHECK_DROPBEAR_IP, _CONNEXION_LAN, _ANCIENNE)
    assert code != 0, "une adresse fixée périmée doit repasser « à faire »"
    code, sortie, texte = _rejouer(tmp_path, _bs._COMMANDE_DROPBEAR_IP, _CONNEXION_LAN, _ANCIENNE)
    assert code == 0, sortie
    assert texte == "MODULES=most\n" + _ATTENDUE + "\n"
    assert "192.168.3.47" in sortie  # l'autre adresse de la carte est signalée
    assert (tmp_path / "initramfs.conf.bak-gestionnaire").read_text(encoding="utf-8") == _ANCIENNE
    code, _, _ = _rejouer(tmp_path, _bs._CHECK_DROPBEAR_IP, _CONNEXION_LAN, texte)
    assert code == 0


@_sans_sh
@pytest.mark.parametrize("connexion", [
    "1.2.3.4 5 82.64.10.20 22",      # adresse publique
    "1.2.3.4 5 100.101.1.2 22",      # VPN en 100.64/10 (Tailscale…)
    "10.8.0.9 5 10.8.0.2 22",        # VPN en adresse privée, sans passerelle
    "",                              # connexion inconnue
])
def test_refus_si_vpn_ou_adresse_publique(tmp_path, connexion):
    code, sortie, texte = _rejouer(tmp_path, _bs._COMMANDE_DROPBEAR_IP, connexion, _ANCIENNE)
    assert code != 0 and "rien n a ete modifie" in sortie
    assert texte == _ANCIENNE


@_sans_sh
def test_check_par_vpn_se_contente_de_la_presence(tmp_path):
    """Par VPN l'appli ne peut pas juger : pas de fausse alerte."""
    code, _, _ = _rejouer(tmp_path, _bs._CHECK_DROPBEAR_IP, "10.8.0.9 5 10.8.0.2 22", _ANCIENNE)
    assert code == 0


@_sans_sh
def test_fichier_absent_remis_depuis_la_copie_sinon_refus(tmp_path):
    code, sortie, texte = _rejouer(tmp_path, _bs._COMMANDE_DROPBEAR_IP, _CONNEXION_LAN, None)
    assert code != 0 and texte is None, sortie
    (tmp_path / "initramfs.conf.bak-gestionnaire").write_text("MODULES=most\n", encoding="utf-8")
    code, sortie, texte = _rejouer(tmp_path, _bs._COMMANDE_DROPBEAR_IP, _CONNEXION_LAN, None)
    assert code == 0, sortie
    assert texte == "MODULES=most\n" + _ATTENDUE + "\n"


# ── Relecture sécurité du 21/12/2026 : PermitRootLogin jamais écrit ───────────
# Sous `sudo sh -c`, `id -un` répond toujours « root » : le nom du compte doit
# être lu AVANT sudo et passé en argument au script.
import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

from parcours import base_saine as _bs  # noqa: E402


def test_durcir_sshd_lit_le_compte_avant_sudo():
    cmd = _shells(_ETAPES["durcir_sshd"])[0]
    assert cmd.startswith("sudo sh -c ")
    assert cmd.endswith(' sh "$(id -un)"')
    assert "id -un" not in _bs._SCRIPT_DURCIR_SSHD


def test_durcir_sshd_check_exige_root_coupe_hors_root():
    check = _ETAPES["durcir_sshd"].check
    assert "^passwordauthentication no$" in check
    assert "^permitrootlogin no$" in check
    assert check.count("sudo") == 1


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh absent")
@pytest.mark.parametrize("compte, root_coupe", [("alice", True), ("root", False)])
def test_durcir_sshd_script_selon_le_compte(tmp_path, compte, root_coupe):
    cible = tmp_path / "10-gestionnaire.conf"
    script = _bs._SCRIPT_DURCIR_SSHD.replace(_bs._DROPIN_SSHD, cible.as_posix())
    subprocess.run(["sh", "-c", script, "sh", compte], check=True)
    contenu = cible.read_text()
    assert "PasswordAuthentication no" in contenu
    assert ("PermitRootLogin no" in contenu) is root_coupe
