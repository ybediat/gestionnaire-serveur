"""tests/test_sudo.py — détection de root et préparation du sudo.

Régression du 26/07/2026 : les gestes des briques 31/32 supposaient un compte
SSH root. Ces tests verrouillent le mécanisme général qui l'a remplacée.

Aucun widget n'est construit : les branches testées sont exactement celles qui
n'atteignent PAS `QInputDialog` (pas de sudo, compte root, mot de passe déjà
mémorisé). La branche qui ouvre le dialogue n'est pas testable sans Qt, et c'est
assumé — c'est la convention du projet.
"""
import shutil

import pytest

from core.ssh import CMD_IP_LAN, CMD_UID, _detecter_ip_lan, _detecter_root, est_refus_sudo
from ui.helpers import (
    bloquer_semis_sudo,
    mot_de_passe_sudo_connu,
    origine_mot_de_passe_sudo,
    oublier_mot_de_passe_sudo,
    preparer_sudo,
    semer_mot_de_passe_sudo,
    sudo_si_disponible,
)


class _Resultat:
    def __init__(self, stdout="", exit_code=0):
        self.stdout = stdout
        self.stderr = ""
        self.exit_code = exit_code


class _Service:
    """Service SSH minimal : `run` scripté, `_est_root` comme le vrai."""

    def __init__(self, resultat=None, leve=False):
        self._resultat = resultat
        self._leve = leve
        self._est_root = None
        self.vues: list[str] = []

    def run(self, cmd, timeout=60, input_data=None):
        self.vues.append(cmd)
        if self._leve:
            raise OSError("canal fermé")
        return self._resultat

    @property
    def est_root(self):
        return self._est_root


@pytest.fixture(autouse=True)
def _memoire_propre():
    """Aucun test ne doit hériter du mot de passe d'un autre."""
    oublier_mot_de_passe_sudo()
    yield
    oublier_mot_de_passe_sudo()


# ------------------------------------------------------------- détection
def test_detecter_root_sur_uid_zero():
    service = _Service(_Resultat("0\n"))
    _detecter_root(service)
    assert service.est_root is True
    assert service.vues == [CMD_UID]


def test_detecter_root_sur_uid_utilisateur():
    service = _Service(_Resultat("1000\n"))
    _detecter_root(service)
    assert service.est_root is False


@pytest.mark.parametrize("resultat,leve", [
    (_Resultat("", 127), False),      # `id` absent (image minimale)
    (None, True),                     # canal cassé
])
def test_detection_impossible_laisse_inconnu(resultat, leve):
    """« Je ne sais pas » doit rester None, pas devenir False ni True : c'est
    ce qui fait redemander le mot de passe, le côté sûr de l'erreur."""
    service = _Service(resultat, leve=leve)
    _detecter_root(service)
    assert service.est_root is None


def test_la_detection_ne_fait_jamais_echouer_la_connexion():
    service = _Service(None, leve=True)
    _detecter_root(service)   # ne doit rien propager


# --------------------------------------------------------- détection IP LAN
def test_detecter_ip_lan_sur_sortie_valide():
    service = _Service(_Resultat("192.168.1.50\n"))
    _detecter_ip_lan(service)
    assert service._ip_lan == "192.168.1.50"
    assert service.vues == [CMD_IP_LAN]


@pytest.mark.parametrize("resultat,leve", [
    (_Resultat("", 127), False),      # `ip` absent (image minimale)
    (_Resultat("", 0), False),        # aucune interface physique trouvée
    (None, True),                     # canal cassé
])
def test_detection_ip_lan_impossible_laisse_vide(resultat, leve):
    """Chaîne vide, jamais None ni une valeur périmée : c'est le signal pour
    `__HOST_LAN__` (core.parcours) de retomber sur `__HOST__`."""
    service = _Service(resultat, leve=leve)
    _detecter_ip_lan(service)
    assert service._ip_lan == ""


def test_la_detection_ip_lan_ne_fait_jamais_echouer_la_connexion():
    service = _Service(None, leve=True)
    _detecter_ip_lan(service)   # ne doit rien propager


# ---------------------------------------------------------- preparer_sudo
def test_commande_sans_sudo_revient_intacte():
    cmd = "docker restart nextcloud-app-1"
    assert preparer_sudo(None, cmd, _Service()) == (cmd, None)


def test_compte_root_ne_demande_aucun_mot_de_passe():
    """Le `sudo` RESTE dans la commande — c'est ce que la confirmation a
    montré, et sudo obéit sans rien demander à root — mais rien ne part sur
    l'entrée standard."""
    service = _Service()
    service._est_root = True
    cmd = "sudo systemctl enable docker"
    assert preparer_sudo(None, cmd, service) == (cmd, None)


def test_mot_de_passe_memorise_est_reutilise_sans_redemander():
    """Un audit qui enchaîne trois corrections ne doit le réclamer qu'une fois.

    On simule la première saisie en peuplant le cache par le module, puis on
    vérifie que le second appel n'ouvre aucun dialogue (il n'y a pas de
    QApplication ici : atteindre QInputDialog ferait échouer le test).
    """
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "secret"
    service = _Service()
    service._est_root = False
    cmd, entree = preparer_sudo(None, "sudo truncate -s 0 /var/lib/docker/x.log", service)
    assert cmd.startswith("sudo -S -p '' truncate")
    assert entree == "secret\n"


def test_oublier_vide_bien_la_memoire():
    """Appelée à chaque perte de la connexion : sans elle, le mot de passe d'un
    serveur serait envoyé au profil suivant."""
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "secret"
    assert oublier_mot_de_passe_sudo() is True   # il y avait bien quelque chose
    assert helpers._MDP_SUDO == {}
    # Second appel : plus rien à oublier → pas de message à l'utilisateur.
    assert oublier_mot_de_passe_sudo() is False


def test_mot_de_passe_sudo_connu():
    """Sert aux Réglages : les boutons « saisir » / « oublier » doivent refléter
    l'état réel, pas en inventer un."""
    from ui import helpers

    assert mot_de_passe_sudo_connu() is False
    helpers._MDP_SUDO["valeur"] = "secret"
    assert mot_de_passe_sudo_connu() is True


# ------------------------- réutilisation du mot de passe SSH (27/07/2026)
# Sur une Ubuntu ordinaire, mot de passe SSH et mot de passe sudo sont ceux du
# MÊME compte : les demander deux fois était une saisie pour rien, et refuser
# de mémoriser le second une fausse sécurité (le coffre peut déjà contenir le
# premier, qui est le même secret).
def test_le_mot_de_passe_ssh_sert_de_mot_de_passe_sudo():
    service = _Service()
    service._est_root = False
    assert semer_mot_de_passe_sudo("mdpDuCompte") is True
    assert origine_mot_de_passe_sudo() == "ssh"
    cmd, entree = preparer_sudo(None, "sudo systemctl restart docker", service)
    assert entree == "mdpDuCompte\n"     # aucune saisie n'a été ouverte


def test_semis_sans_mot_de_passe_ssh_ne_fait_rien():
    """Authentification par clé : rien à réutiliser, la saisie aura lieu."""
    assert semer_mot_de_passe_sudo(None) is False
    assert semer_mot_de_passe_sudo("") is False
    assert mot_de_passe_sudo_connu() is False


def test_semis_ne_remplace_pas_un_mot_de_passe_saisi():
    """Une saisie explicite (rattrapage après refus) fait autorité."""
    from ui import helpers

    helpers._MDP_SUDO.update({"valeur": "saisiALaMain", "origine": "saisi"})
    assert semer_mot_de_passe_sudo("mdpSSH") is False
    assert helpers._MDP_SUDO["valeur"] == "saisiALaMain"


def test_apres_un_refus_le_mot_de_passe_ssh_n_est_plus_reseme():
    """Sinon l'oubli automatique serait suivi d'un nouveau semis du même mot de
    passe perdant, et chaque action rejouerait la tentative refusée."""
    assert semer_mot_de_passe_sudo("mdpSSH") is True
    oublier_mot_de_passe_sudo()
    bloquer_semis_sudo()
    assert semer_mot_de_passe_sudo("mdpSSH") is False
    assert mot_de_passe_sudo_connu() is False


def test_la_deconnexion_debloque_le_semis():
    """Une nouvelle connexion a le droit de retenter : le blocage vaut pour la
    session, pas pour la vie de l'appli (changement de profil, par exemple)."""
    bloquer_semis_sudo()
    oublier_mot_de_passe_sudo()          # appelée à toute perte de connexion
    assert semer_mot_de_passe_sudo("mdpSSH") is True


# ------------------------------------------------- refus du mot de passe
# Sans cette détection, une faute de frappe condamne toute la session : le
# mauvais mot de passe reste en mémoire et chaque action root échoue ensuite
# sans explication.
@pytest.mark.parametrize("sortie", [
    "[sudo] password for yannis: Sorry, try again.",
    "sudo: 3 incorrect password attempts",
    "sudo: no password was provided",
    "Désolé, essayez de nouveau.",
    "sudo : 1 tentative de mot de passe incorrecte",
])
def test_refus_sudo_reconnu(sortie):
    assert est_refus_sudo("sudo -S -p '' systemctl restart docker", sortie) is True


@pytest.mark.parametrize("cmd,sortie", [
    # Sortie d'un autre programme : ne doit RIEN oublier. Sans ce garde-fou, un
    # psql qui refuse une connexion effacerait un mot de passe sudo valide.
    ("docker exec -i pg psql", "FATAL: mot de passe incorrect pour l'utilisateur"),
    # Refus du noyau, pas du mot de passe : la commande manquait de root, le
    # mot de passe mémorisé est peut-être parfaitement bon.
    ("sudo -S -p '' tar czf /x.tar.gz /etc", "tar: /etc/shadow: Permission denied"),
    ("sudo -S -p '' systemctl restart docker", ""),
])
def test_pas_de_faux_positif(cmd, sortie):
    assert est_refus_sudo(cmd, sortie) is False


def test_le_mot_de_passe_n_apparait_jamais_dans_la_commande():
    """Il part sur stdin, jamais en argument : sinon il serait visible dans
    `ps` sur le serveur et dans le journal de l'appli."""
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "M0nS3cret"
    service = _Service()
    service._est_root = False
    cmd, entree = preparer_sudo(None, "sudo ufw allow 443/tcp", service)
    assert "M0nS3cret" not in cmd
    assert entree == "M0nS3cret\n"


def test_un_seul_sudo_est_reecrit():
    """`preparer_sudo` n'agit qu'en tête : un second `sudo` réclamerait un
    terminal. C'est pourquoi les scripts s'enveloppent en `sudo sh -c '…'`."""
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "x"
    service = _Service()
    service._est_root = False
    cmd, _ = preparer_sudo(None, "sudo sh -c 'echo sudo est cite ici'", service)
    assert cmd.count("-S -p ''") == 1


def test_etat_inconnu_demande_le_mot_de_passe():
    """`est_root` à None → on ne saute pas la demande. Ici le cache évite le
    dialogue, mais le chemin emprunté est bien celui du sudo."""
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "x"
    service = _Service()          # _est_root reste None
    cmd, entree = preparer_sudo(None, "sudo systemctl enable docker", service)
    assert "-S -p ''" in cmd
    assert entree == "x\n"


def test_sans_service_le_comportement_reste_celui_d_avant():
    """`ssh` optionnel : un appelant qui ne le passe pas garde l'ancien chemin."""
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "x"
    cmd, entree = preparer_sudo(None, "sudo systemctl enable docker")
    assert "-S -p ''" in cmd
    assert entree == "x\n"


# ------------------------------- deux secrets sur la même entrée standard
# Cas de la brique 10 : `cryptsetup --key-file=-` lit déjà la passphrase sur
# stdin, où `sudo -S` veut son mot de passe. Les deux s'y suivent, sudo
# d'abord : il lit sa ligne octet par octet et laisse le reste au programme.
def test_passphrase_suit_le_mot_de_passe_sudo():
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "mdpSudo"
    service = _Service()
    service._est_root = False
    cmd, entree = preparer_sudo(
        None, "sudo cryptsetup luksOpen --key-file=- /dev/sdc1 sauvegardes",
        service, entree_programme="passphraseLUKS",
    )
    from core.ssh import ENVELOPPE_ENTREE, REPERE_FIN_SUDO

    # Le programme est lancé derrière l'enveloppe qui saute jusqu'au repère.
    assert cmd == ("sudo -S -p '' " + ENVELOPPE_ENTREE
                   + " cryptsetup luksOpen --key-file=- /dev/sdc1 sauvegardes")
    assert entree == "mdpSudo\n" + REPERE_FIN_SUDO + "\npassphraseLUKS"
    # Aucun des deux secrets ne doit se retrouver dans la commande.
    assert "mdpSudo" not in cmd and "passphraseLUKS" not in cmd


def _executer_enveloppe(entree: str) -> str:
    """Joue l'enveloppe avec un vrai `sh` ; `cat` tient lieu de cryptsetup."""
    import subprocess

    from core.ssh import ENVELOPPE_ENTREE

    sortie = subprocess.run(
        ENVELOPPE_ENTREE + " cat", shell=True, input=entree.encode(),
        capture_output=True, timeout=10, executable=shutil.which("sh"),
    )
    assert sortie.returncode == 0, sortie.stderr
    return sortie.stdout.decode()


@pytest.mark.skipif(shutil.which("sh") is None, reason="pas de shell POSIX ici")
def test_sudo_qui_ne_lit_pas_sa_ligne_ne_pollue_pas_la_passphrase():
    """Relecture du 26/11/2026 : règle NOPASSWD ou identifiants en cache, sudo
    ne lit RIEN. Sans le repère, `cryptsetup` recevait « mdp + \\n + phrase »
    comme clé. Avec, il ne reçoit que la passphrase, sans saut de ligne."""
    from core.ssh import REPERE_FIN_SUDO

    # sudo n'a rien lu : l'enveloppe voit d'abord le mot de passe.
    assert _executer_enveloppe(f"mdpSudo\n{REPERE_FIN_SUDO}\nphrase") == "phrase"
    # sudo a lu sa ligne : l'enveloppe commence au repère.
    assert _executer_enveloppe(f"{REPERE_FIN_SUDO}\nphrase") == "phrase"


@pytest.mark.skipif(shutil.which("sh") is None, reason="pas de shell POSIX ici")
def test_sans_repere_rien_n_est_lance():
    import subprocess

    from core.ssh import ENVELOPPE_ENTREE

    sortie = subprocess.run(
        ENVELOPPE_ENTREE + " echo LANCE", shell=True, input=b"mdpSudo\nphrase",
        capture_output=True, timeout=10, executable=shutil.which("sh"),
    )
    assert sortie.returncode == 1 and b"LANCE" not in sortie.stdout


def test_fake_reconnait_la_commande_sous_l_enveloppe():
    from core.ssh import ENVELOPPE_ENTREE, sans_enveloppe_entree

    cmd = "sudo -S -p '' " + ENVELOPPE_ENTREE + " cryptsetup luksOpen x y"
    assert sans_enveloppe_entree(cmd) == "sudo -S -p '' cryptsetup luksOpen x y"


def test_compte_root_laisse_la_passphrase_seule_sur_stdin():
    """Sur un compte root, sudo ne lit rien : une ligne de trop décalerait tout
    et `cryptsetup` prendrait le mot de passe sudo pour la passphrase."""
    service = _Service()
    service._est_root = True
    cmd, entree = preparer_sudo(
        None, "sudo cryptsetup luksOpen --key-file=- /dev/sdc1 sauvegardes",
        service, entree_programme="passphraseLUKS",
    )
    assert entree == "passphraseLUKS"


# ------------------------------------ lectures automatiques (sans dialogue)
def test_sudo_si_disponible_rend_none_quand_le_mot_de_passe_manque():
    """Rafraîchir une page ne doit jamais ouvrir de dialogue tout seul : sans
    mot de passe en mémoire, l'appelant affiche « indisponible »."""
    service = _Service()
    service._est_root = False
    assert sudo_si_disponible("sudo sh -c 'fail2ban-client status'", service) == (None, None)


def test_sudo_si_disponible_utilise_le_mot_de_passe_deja_connu():
    from ui import helpers

    helpers._MDP_SUDO["valeur"] = "secret"
    service = _Service()
    service._est_root = False
    cmd, entree = sudo_si_disponible("sudo dmesg -T", service)
    assert cmd == "sudo -S -p '' dmesg -T"
    assert entree == "secret\n"


def test_sudo_si_disponible_sur_compte_root_et_sur_commande_ordinaire():
    service = _Service()
    service._est_root = True
    assert sudo_si_disponible("sudo dmesg -T", service) == ("sudo dmesg -T", None)
    assert sudo_si_disponible("df -h", _Service()) == ("df -h", None)


def test_commande_sans_sudo_conserve_son_entree_programme():
    """Une commande sans `sudo` (mot de passe Postgres d'un dump, par exemple)
    ne doit pas perdre son entrée standard au passage."""
    service = _Service()
    cmd, entree = preparer_sudo(None, "docker exec -i pg pg_dumpall", service,
                                entree_programme="mdpPostgres")
    assert (cmd, entree) == ("docker exec -i pg pg_dumpall", "mdpPostgres")
