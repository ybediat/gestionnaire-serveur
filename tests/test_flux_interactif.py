"""Tests de la brique 23 (console interactive) — sans Qt, sans serveur.

C'est ici que se joue la qualité de la brique : elle n'a **pas** de mode
`--fake` (décision actée — simuler un dialogue demanderait un mini-moteur de
scénario pour un bénéfice de démonstration faible). L'absence de démo ne
dispense pas de tests ; elle les rend indispensables.

Couvre : `decouper_flux` sous tous ses angles (le point dur : les invites
écrites sans saut de ligne), le filtrage ANSI, la détection des programmes
plein écran et des invites de mot de passe, l'exclusion `interactif` ×
`input_data`, et le contrat du service factice.

Importer `modules.console` charge PySide6 mais n'instancie aucun widget.
"""
import inspect
import threading

import pytest

from core.ssh import (
    FakeSshService,
    SshService,
    _StreamReader,
    decouper_flux,
    filtrer_ansi,
)
from modules.console import chemin_edite, commande_plein_ecran
from ui.console_interactive import invite_demande_secret


# ============================================================================
#                             DECOUPER_FLUX
# ============================================================================
def test_une_ligne_complete():
    lignes, tampon, invite = decouper_flux("", "bonjour\n", False)
    assert (lignes, tampon, invite) == (["bonjour"], "", False)


def test_deux_lignes_en_un_morceau():
    lignes, tampon, _ = decouper_flux("", "une\ndeux\n", False)
    assert lignes == ["une", "deux"]
    assert tampon == ""


def test_ligne_coupee_en_deux_morceaux():
    lignes, tampon, invite = decouper_flux("", "bon", False)
    assert (lignes, tampon, invite) == ([], "bon", False)
    lignes, tampon, invite = decouper_flux(tampon, "jour\n", False)
    assert (lignes, tampon, invite) == (["bonjour"], "", False)


def test_retours_chariot_normalises():
    lignes, _, _ = decouper_flux("", "windows\r\nmac\rfin\n", False)
    assert lignes == ["windows", "mac", "fin"]


def test_morceau_vide_sans_silence_ne_change_rien():
    lignes, tampon, invite = decouper_flux("reste", "", False)
    assert (lignes, tampon, invite) == ([], "reste", False)


def test_tampon_partiel_sans_silence_est_conserve():
    """Sans silence, un texte sans saut de ligne attend la suite : rien n'est émis."""
    lignes, tampon, invite = decouper_flux("", "Continue? [Y/n] ", False)
    assert lignes == []
    assert tampon == "Continue? [Y/n] "
    assert invite is False


def test_tampon_partiel_avec_silence_devient_une_invite():
    """LE POINT DUR : « Continue? [Y/n] » est écrit SANS saut de ligne.

    Sans ce vidage, un découpage sur `\\n` ne l'émettrait jamais et
    l'utilisateur verrait un flux figé sans savoir qu'on l'attend.
    """
    lignes, tampon, invite = decouper_flux("Continue? [Y/n] ", "", True)
    assert lignes == ["Continue? [Y/n] "]
    assert tampon == ""          # vidé : c'est ce qui empêche la ré-émission
    assert invite is True


def test_une_invite_n_est_jamais_emise_deux_fois():
    """Le tour de boucle suivant ne doit rien réémettre (silence permanent)."""
    _lignes, tampon, _ = decouper_flux("Password: ", "", True)
    for _ in range(5):
        lignes, tampon, invite = decouper_flux(tampon, "", True)
        assert lignes == []
        assert invite is False


def test_invite_puis_suite_de_la_sortie():
    lignes, tampon, invite = decouper_flux("", "Password: ", True)
    assert (lignes, invite) == (["Password: "], True)
    lignes, tampon, invite = decouper_flux(tampon, "\nok\n", False)
    assert lignes == ["", "ok"]
    assert (tampon, invite) == ("", False)


def test_silence_sans_tampon_n_invente_rien():
    lignes, tampon, invite = decouper_flux("", "", True)
    assert (lignes, tampon, invite) == ([], "", False)


def test_lecteur_preserve_un_caractere_utf8_coupe_entre_deux_blocs():
    class Canal:
        def __init__(self):
            texte = "déjà prêt\n".encode("utf-8")
            coupure = texte.index("é".encode("utf-8")) + 1
            self.blocs = [texte[:coupure], texte[coupure:], b""]

        def settimeout(self, _timeout):
            pass

        def recv(self, _taille):
            return self.blocs.pop(0)

        def recv_stderr_ready(self):
            return False

        def exit_status_ready(self):
            return not self.blocs

        def recv_ready(self):
            return bool(self.blocs)

        def recv_exit_status(self):
            return 0

    lecteur = _StreamReader(Canal(), threading.Event())
    lignes = []
    codes = []
    lecteur.line.connect(lignes.append)
    lecteur.done.connect(codes.append)

    lecteur.run()

    assert lignes == ["déjà prêt"]
    assert codes == [0]


def test_lignes_completes_et_tampon_partiel_dans_le_meme_morceau():
    lignes, tampon, invite = decouper_flux("", "fait\nEntrer le nom : ", False)
    assert lignes == ["fait"]
    assert tampon == "Entrer le nom : "
    assert invite is False


# ============================================================================
#                             FILTRAGE ANSI
# ============================================================================
def test_filtrage_ansi_retire_les_couleurs_et_garde_le_texte():
    assert filtrer_ansi("\x1b[0;32mOK\x1b[0m") == "OK"
    assert filtrer_ansi("\x1b[1;31mErreur\x1b[0m : fichier absent") == (
        "Erreur : fichier absent"
    )


def test_filtrage_ansi_sans_sequence_ne_touche_a_rien():
    assert filtrer_ansi("ls -l /etc") == "ls -l /etc"
    assert filtrer_ansi("") == ""


# ============================================================================
#                        DÉTECTION « PLEIN ÉCRAN »
# ============================================================================
@pytest.mark.parametrize(
    "cmd, attendu",
    [
        ("htop", "htop"),
        ("sudo nano /etc/hosts", "nano"),
        ("less /var/log/syslog", "less"),
        ("sudo -u postgres vim /tmp/x", "vim"),
        ("EDITOR=vi man ssh", "man"),
        ("/usr/bin/top", "top"),
    ],
)
def test_programmes_plein_ecran_detectes(cmd, attendu):
    assert commande_plein_ecran(cmd) == attendu


@pytest.mark.parametrize(
    "cmd",
    ["ls -l", "docker ps", "cat fichier", "df -h", "sudo apt-get update",
     "grep -r topless .", "echo nano", "", "   "],
)
def test_pas_de_faux_positifs(cmd):
    """Un avertissement de trop use l'attention : mieux vaut un faux négatif."""
    assert commande_plein_ecran(cmd) == ""


# ============================================================================
#          LE CHEMIN QU'ON REPREND POUR L'ÉDITEUR INTÉGRÉ (brique 70)
# ============================================================================
# `sudo nano /etc/hosts` ne se lance pas, mais l'avertissement propose « Éditer
# ici » : autant ouvrir le fichier que l'utilisateur avait en tête plutôt qu'un
# champ vide.
@pytest.mark.parametrize(
    "cmd, attendu",
    [
        ("nano /etc/hosts", "/etc/hosts"),
        ("sudo nano /opt/stacks/wordpress/uploads.ini",
         "/opt/stacks/wordpress/uploads.ini"),
        ("sudo -u postgres vim /tmp/x", "/tmp/x"),
        ("nano", ""),
        ("nano fichier-relatif.txt", ""),
        ("", ""),
    ],
)
def test_chemin_repris_pour_l_editeur(cmd, attendu):
    assert chemin_edite(cmd) == attendu


# ============================================================================
#                    DÉTECTION D'UNE INVITE DE MOT DE PASSE
# ============================================================================
@pytest.mark.parametrize(
    "invite",
    ["Password:", "password for yannis:", "[sudo] mot de passe de yannis : ",
     "Enter passphrase for key '/root/.ssh/id_ed25519':",
     "Retype new PASSWORD:", "Enter pass phrase for private key:",
     "Enter PIN:", "OTP code:", "Paste access token:",
     "Saisissez le jeton :", "API key:", "Secret:",
     "Code de vérification :", "Authentication code:",
     "Code de récupération :", "Enter your 2FA code:", "Passcode:"],
)
def test_invite_de_secret_reconnue(invite):
    assert invite_demande_secret(invite) is True


@pytest.mark.parametrize(
    "invite",
    ["Continue? [Y/n] ", "Do you want to continue? [Y/n]",
     "Entrer le nom du fichier : ", "Spinning up the service...",
     "Show tokenization details?", "Secretion rate:", ""],
)
def test_invite_ordinaire_non_masquee(invite):
    assert invite_demande_secret(invite) is False


# ============================================================================
#                        CONTRAT DES SERVICES SSH
# ============================================================================
def test_interactif_et_input_data_s_excluent():
    """Les fusionner réintroduirait la fuite de mot de passe de la brique 22."""
    service = SshService.__new__(SshService)     # aucune connexion nécessaire
    with pytest.raises(ValueError):
        SshService.stream(service, "cmd", input_data="secret\n", interactif=True)


def test_capacite_declaree_par_le_service():
    """La page bascule sur CETTE capacité, jamais sur un isinstance ni sur --fake."""
    assert SshService.supporte_interactif.fget(None) is True
    assert FakeSshService().supporte_interactif is False


def test_fake_accepte_les_deux_parametres_sans_lever():
    service = FakeSshService()
    handle = service.stream("uname -a", input_data="ignoré\n", interactif=True)
    try:
        assert handle is not None
        assert handle.interactif is False  # le fake ne prétend pas dialoguer
    finally:
        # `stop()` seul ne suffit PAS ici : c'est le seul test de la suite qui
        # démarre un vrai QThread, et il n'y a pas de boucle d'événements pour
        # le laisser mourir. Un thread encore vivant à l'arrêt de l'interpréteur
        # fait planter Qt (`qFatal`) et rend un code de sortie non nul pour
        # toute la suite. Voir `StreamHandle.attendre_fin`.
        assert handle.attendre_fin() is True


def test_le_pty_interactif_est_conditionnel():
    """Le mode `input_data` doit rester SANS pty (sinon le secret est ré-affiché)."""
    source = inspect.getsource(SshService.stream)
    assert 'get_pty(term="dumb"' in source
    assert "elif input_data is None:" in source


def test_apt_interactif_ne_prepare_pas_sudo_par_stdin():
    """Le mot de passe est tapé dans le pty, comme dans une session SSH réelle."""
    from modules.updates import UpdatesPage

    source = inspect.getsource(UpdatesPage._apt_lancer)
    assert "a_lancer, entree = cmd, None" in source
    assert "interactif=interactif" in source


def test_console_permet_a_apt_de_garder_les_deux_interruptions():
    """La garde doit couvrir Ctrl-C et la fermeture brutale du canal."""
    from ui.console_interactive import ConsoleInteractive

    source_ctrl_c = inspect.getsource(ConsoleInteractive._send_ctrl_c)
    source_stop = inspect.getsource(ConsoleInteractive._stop)
    assert '_interruption_autorisee("ctrl_c")' in source_ctrl_c
    assert '_interruption_autorisee("stop")' in source_stop


def test_apt_audite_dpkg_apres_une_operation_sensible():
    from modules.updates import UpdatesPage

    source = inspect.getsource(UpdatesPage._on_apt_finished)
    assert "build_audit_dpkg_cmd" in source
    assert "_on_apt_audit" in source


def test_apt_bloque_les_installations_si_dpkg_est_incertain():
    from modules.updates import UpdatesPage

    source = inspect.getsource(UpdatesPage._apt_set_controls_enabled)
    assert "_apt_reparation_necessaire" in source
    assert "_apt_audit_a_relancer" in source
    assert "not dpkg_incertain" in source


def test_send_ne_journalise_que_la_longueur():
    """Une saisie est peut-être un mot de passe : son contenu ne sort jamais."""
    from core.ssh import StreamHandle

    source = inspect.getsource(StreamHandle.send)
    traces = [ligne for ligne in source.splitlines() if "journal." in ligne]
    assert traces
    for trace in traces:
        assert "len(texte)" in trace
        assert "{texte}" not in trace
        assert "{charge}" not in trace
