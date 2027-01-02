"""tests/test_parcours.py — moteur d'assistant d'installation (brique 12), sans Qt.

On teste la LOGIQUE (substitutions, réécriture sudo, machine à états, registre,
garde-fous globaux, fake à état). Aucun widget n'est instancié.

Astuce d'exécution synchrone : le moteur ne dépend que des *contrats* `run_async`
(appeler `on_done(result)`) et `stream` (émettre `line_received`/`finished` sur un
objet exposant `.connect()`). En branchant un double synchrone (`_SshSync`) qui
livre immédiatement, tout le déroulement s'exécute d'un trait, sans boucle
d'événements — voir `stream_synchrone` dans `conftest.py` pour le second contrat.
"""
from __future__ import annotations

import re

import pytest
from PySide6.QtCore import QCoreApplication

from core.parcours import (
    BlocAColler,
    Commande,
    DeroulementParcours,
    Etape,
    Etat,
    Parcours,
    charger_fake_constats,
    charger_parcours,
    charger_tous_les_parcours,
    chemin_donnees_application,
    commande_ecrire_fichier_sudo,
    contient_sudo,
    normaliser_chemin_donnees_hote,
    reecrire_sudo,
    substituer_jetons,
)
from core.parcours_fake import FakeParcoursSsh
from core.ssh import CommandResult
from core.fake_fixtures import FIXTURES
from conftest import stream_synchrone

# QObject/signaux : une instance de QCoreApplication suffit (pas de widgets).
_app = QCoreApplication.instance() or QCoreApplication([])


# ============================================================================
#                                  DOUBLES
# ============================================================================
class _Config:
    """Config minimale : seules stacks_dir / backup_dir sont lues par le moteur."""

    def __init__(self, stacks="/opt/stacks", backup="/srv/backups"):
        self._d = {"stacks_dir": stacks, "backup_dir": backup}

    def get(self, key):
        return self._d[key]


class _SshSync:
    """Double SSH synchrone : `run_async`/`stream` livrent immédiatement.

    `reponses` : liste de (regex, exit_code, stdout, stderr). Première qui matche.
    Commande sans correspondance → exit 0 par défaut (les tests fournissent ce
    qu'il faut).
    """

    def __init__(self, reponses=None, defaut=0):
        self._reponses = reponses or []
        self._defaut = defaut
        self.executees: list[tuple[str, object]] = []

    def _resoudre(self, cmd):
        code, out, err = self._defaut, "", ""
        for rx, c, o, e in self._reponses:
            if re.search(rx, cmd):
                code, out, err = c, o, e
                break
        return code, out, err

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        self.executees.append((cmd, input_data))
        code, out, err = self._resoudre(cmd)
        on_done(CommandResult(code, out, err, 0.0))

    def stream(self, cmd, input_data=None, interactif=False):
        self.executees.append((cmd, input_data))
        code, out, err = self._resoudre(cmd)
        return stream_synchrone(out, err, code)


def _moteur(parcours, ssh, *, user="root", host="srv", sudo="secret", actions=None):
    return DeroulementParcours(
        parcours,
        ssh,
        _Config(),
        user=user,
        host=host,
        actions=actions or {},
        demander_sudo=lambda: sudo,
    )


def _parcours_une_etape(etape: Etape) -> Parcours:
    return Parcours("t", "T", "desc", (etape,))


def test_cible_secondaire_absente_ne_retombe_jamais_sur_le_primaire():
    primaire = _SshSync()
    etape = Etape("replica", "Réplica", "e", cible="replica", check="hostname")
    moteur = _moteur(
        _parcours_une_etape(etape),
        {"primaire": primaire},
        user={"primaire": "root", "replica": "root"},
        host={"primaire": "srv-a", "replica": "srv-b"},
    )
    sorties = []
    moteur.sortie.connect(lambda _etape_id, texte: sorties.append(texte))

    moteur.verifier("replica")

    assert primaire.executees == []
    assert moteur.etat("replica") == Etat.A_FAIRE
    assert any("non connectée" in texte for texte in sorties)


def test_cible_secondaire_debranchee_n_est_plus_utilisee():
    primaire = _SshSync()
    replica = _SshSync()
    etape = Etape("replica", "Réplica", "e", cible="replica", check="hostname")
    moteur = _moteur(
        _parcours_une_etape(etape),
        {"primaire": primaire, "replica": replica},
        user={"primaire": "root", "replica": "root"},
        host={"primaire": "srv-a", "replica": "srv-b"},
    )

    moteur.retirer_ssh("replica")
    moteur.verifier("replica")

    assert primaire.executees == []
    assert replica.executees == []
    assert moteur.etat("replica") == Etat.A_FAIRE


# ============================================================================
#                       SUBSTITUTIONS & RÉÉCRITURE SUDO
# ============================================================================
def test_fake_parcours_ssh_expose_la_meme_api_sftp_que_linterieur():
    # Le docstring de FakeParcoursSsh promet « Même API exacte que SshService /
    # FakeSshService » : sftp_get avait sa délégation, sftp_put pas — un
    # parcours qui uploaderait un fichier en --fake aurait levé AttributeError.
    fake = FakeParcoursSsh(fake_etat=[], fake_checks=[])
    assert hasattr(fake, "sftp_get")
    assert hasattr(fake, "sftp_put")
    assert hasattr(fake, "stop_all_streams")
    assert hasattr(fake, "attendre_fin_des_flux")


def test_substituer_jetons_simple():
    txt = "ssh __USER__@__HOST__ dans __STACKS_DIR__ et __BACKUP_DIR__"
    jetons = {
        "__USER__": "yannis",
        "__HOST__": "10.0.0.5",
        "__STACKS_DIR__": "/opt/stacks",
        "__BACKUP_DIR__": "/srv/backups",
    }
    assert substituer_jetons(txt, jetons) == "ssh yannis@10.0.0.5 dans /opt/stacks et /srv/backups"


def test_normaliser_chemin_donnees_hote_accepte_absolu_et_repli():
    assert normaliser_chemin_donnees_hote("/mnt/cloud/", "/repli") == "/mnt/cloud"
    assert normaliser_chemin_donnees_hote("", "/opt/stacks/opencloud/data") == (
        "/opt/stacks/opencloud/data"
    )


@pytest.mark.parametrize(
    "chemin",
    [
        "relatif/data",
        "/",
        "/mnt/data cloud",
        "/mnt/data:cloud",
        "/mnt/data;id",
        "/mnt/../etc",
    ],
)
def test_normaliser_chemin_donnees_hote_refuse_les_chemins_dangereux(chemin):
    with pytest.raises(ValueError):
        normaliser_chemin_donnees_hote(chemin, "/repli")


def test_chemin_donnees_application_ajoute_le_nom_seulement_si_option_active():
    assert chemin_donnees_application(
        True, "/mnt/data", "opencloud", "/opt/stacks/opencloud/data"
    ) == "/mnt/data/opencloud"
    assert chemin_donnees_application(
        False, "/mnt/data", "opencloud", "/opt/stacks/opencloud/data"
    ) == "/opt/stacks/opencloud/data"
    assert chemin_donnees_application(
        True, "", "opencloud", "/opt/stacks/opencloud/data"
    ) == "/opt/stacks/opencloud/data"

def test_etape_creation_backward_compatible():
    e = Etape("id", "Titre", "Explication")
    assert e.essentiel == ""
    assert e.aller_plus_loin == ""
    assert e.aide_echec == ""
    assert e.bilan == ""
    assert e.section == ""
    
def test_commande_creation_backward_compatible():
    c = Commande("echo ok")
    assert c.legende == ""


def test_bloc_a_coller_substitue_les_jetons():
    etape = Etape(
        "manuel",
        "Manuel",
        "e",
        type="manuelle",
        blocs=(
            BlocAColler(
                "compose.yaml",
                "host=__HOST__\nsecret=__ALEA__",
                destination="Dockge __STACKS_DIR__/demo",
                explication="Coller pour __USER__",
            ),
        ),
    )
    moteur = _moteur(_parcours_une_etape(etape), _SshSync(), user="alice", host="srv")

    bloc = moteur.blocs_affiches(etape)[0]
    assert bloc.titre == "compose.yaml"
    assert "host=srv" in bloc.contenu
    assert re.search(r"secret=[0-9a-f]{16}", bloc.contenu)
    assert bloc.destination == "Dockge /opt/stacks/demo"
    assert bloc.explication == "Coller pour alice"


def test_host_lan_retombe_sur_host_si_service_sans_ip_lan():
    """`_SshSync` (double de test) n'expose pas `.ip_lan` : `__HOST_LAN__` doit
    alors retomber sur `__HOST__`, comme un service jamais connecté."""
    etape = Etape("e", "E", "adresse : __HOST_LAN__")
    moteur = _moteur(_parcours_une_etape(etape), _SshSync(), host="10.0.0.5")

    assert moteur.texte_substitue(etape, "adresse : __HOST_LAN__") == "adresse : 10.0.0.5"


def test_host_lan_utilise_ip_lan_du_service_ssh():
    """Une fois l'IP LAN détectée par le service SSH (`core.ssh._detecter_ip_lan`),
    `__HOST_LAN__` la reflète — même si `__HOST__` (l'hôte de connexion) est une
    adresse distante différente (VPN, DDNS)."""

    class _SshAvecIpLan(_SshSync):
        ip_lan = "192.168.1.50"

    etape = Etape("e", "E", "e")
    moteur = _moteur(_parcours_une_etape(etape), _SshAvecIpLan(), host="vpn.exemple.fr")

    assert moteur.texte_substitue(etape, "__HOST__ / __HOST_LAN__") == "vpn.exemple.fr / 192.168.1.50"


def test_stacks_dir_avec_slash_final_ne_double_pas_le_separateur():
    etape = Etape(
        "stack",
        "Stack",
        "e",
        commandes=(Commande("test -f __STACKS_DIR__/paperless/compose.yaml"),),
    )
    moteur = _moteur(
        _parcours_une_etape(etape),
        _SshSync(),
    )
    moteur._config = _Config(stacks="/opt/stacks/", backup="/srv/backups/")

    assert moteur.commandes_affichees(etape)[0] == "test -f /opt/stacks/paperless/compose.yaml"


def test_substitution_ne_touche_pas_aux_templates_docker():
    txt = "docker ps --format '{{.Names}}'"
    jetons = {"__USER__": "yannis", "__HOST__": "h", "__STACKS_DIR__": "s", "__BACKUP_DIR__": "b"}
    assert substituer_jetons(txt, jetons) == "docker ps --format '{{.Names}}'"


def test_alea_stable_par_etape_et_different_entre_etapes():
    e1 = Etape("un", "Un", "compose avec __ALEA__", commandes=(Commande("echo __ALEA__"),))
    e2 = Etape("deux", "Deux", "compose avec __ALEA__", commandes=(Commande("echo __ALEA__"),))
    parcours = Parcours("p", "P", "d", (e1, e2))
    moteur = _moteur(parcours, _SshSync())

    a1 = moteur.commandes_affichees(e1)[0]
    a1_bis = moteur.commandes_affichees(e1)[0]
    a2 = moteur.commandes_affichees(e2)[0]

    assert a1 == a1_bis          # stable pour une même étape (session)
    assert a1 != a2              # différent entre étapes
    assert re.fullmatch(r"echo [0-9a-f]{16}", a1)


def test_reecrire_sudo_ajoute_lecture_stdin():
    assert reecrire_sudo("sudo apt-get update") == "sudo -S -p '' apt-get update"


def test_commande_ecrire_fichier_sudo_garde_stdin_pour_sudo():
    commande = commande_ecrire_fichier_sudo("/etc/x", "a\nb\n").shell
    assert commande.startswith("sudo sh -c ")
    assert "cat > /etc/x" in commande
    assert "| sudo" not in commande


def test_commande_ecrire_fichier_sudo_peut_preserver_un_fichier_existant():
    commande = commande_ecrire_fichier_sudo(
        "/etc/x", "contenu\n", ecraser=False,
    ).shell
    assert "if [ -e /etc/x ] || [ -L /etc/x ]; then exit 0; fi" in commande
    assert "cat > /etc/x" in commande


def test_reecrire_sudo_idempotent():
    once = reecrire_sudo("sudo apt-get update")
    assert reecrire_sudo(once) == once  # pas de double -S


def test_contient_sudo():
    assert contient_sudo("sudo systemctl restart cron")
    assert not contient_sudo("systemctl is-active cron")


# ============================================================================
#                     RÉÉCRITURE SUDO AU FIL DE L'EXÉCUTION
# ============================================================================
def test_execution_non_root_passe_le_mdp_par_stdin_jamais_en_argv():
    etape = Etape(
        "htop", "htop",
        "installer",
        check="command -v htop",
        commandes=(Commande("sudo apt-get install -y htop"),),
    )
    ssh = _SshSync(reponses=[(r"command -v htop", 1, "", "")])  # check échoue → on installe
    moteur = _moteur(_parcours_une_etape(etape), ssh, user="yannis", sudo="s3cr3t")
    moteur.executer("htop")

    # La commande d'installation a bien été exécutée avec -S et le mdp en stdin.
    install = [c for c in ssh.executees if "apt-get install" in c[0]]
    assert install, "la commande d'installation n'a pas été exécutée"
    cmd, input_data = install[0]
    assert "sudo -S -p ''" in cmd
    assert input_data == "s3cr3t"
    assert "s3cr3t" not in cmd            # le secret n'apparaît JAMAIS dans la commande
    assert moteur.etat("htop") == Etat.REUSSIE


def test_execution_root_ne_reecrit_pas_et_sans_mdp():
    etape = Etape(
        "htop", "htop", "installer",
        check="command -v htop",
        commandes=(Commande("sudo apt-get install -y htop"),),
    )
    ssh = _SshSync(reponses=[(r"command -v htop", 1, "", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh, user="root")
    moteur.executer("htop")

    cmd, input_data = [c for c in ssh.executees if "apt-get install" in c[0]][0]
    assert cmd == "sudo apt-get install -y htop"   # inchangée
    assert input_data is None


def test_check_sudo_traite_comme_les_commandes():
    etape = Etape("x", "X", "e", check="sudo sshd -T | grep -q foo",
                  commandes=(Commande("echo ok"),))
    ssh = _SshSync(reponses=[(r"sshd -T", 1, "", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh, user="yannis", sudo="pw")
    moteur.executer("x")
    check = [c for c in ssh.executees if "sshd -T" in c[0]][0]
    assert "sudo -S -p ''" in check[0]
    assert check[1] == "pw"


# ============================================================================
#                              MACHINE À ÉTATS
# ============================================================================
def test_condition_fausse_donne_non_concernee():
    etape = Etape("c", "C", "e", condition="test -d /bureau",
                  check="command -v x", commandes=(Commande("echo ok"),))
    ssh = _SshSync(reponses=[(r"test -d /bureau", 1, "", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    moteur.executer("c")
    assert moteur.etat("c") == Etat.NON_CONCERNEE


def test_check_ok_donne_deja_fait_sans_executer():
    etape = Etape("d", "D", "e", check="command -v htop",
                  commandes=(Commande("sudo apt-get install -y htop"),))
    ssh = _SshSync(reponses=[(r"command -v htop", 0, "", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    moteur.executer("d")
    assert moteur.etat("d") == Etat.DEJA_FAIT
    assert not any("apt-get" in c[0] for c in ssh.executees)


def test_commande_echouee_arrete_la_sequence():
    etape = Etape(
        "s", "S", "e",
        commandes=(Commande("faux-1"), Commande("faux-2")),
    )
    ssh = _SshSync(reponses=[(r"faux-1", 3, "", "boom")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    moteur.executer("s")
    assert moteur.etat("s") == Etat.ECHOUEE
    assert any("faux-1" in c[0] for c in ssh.executees)
    assert not any("faux-2" in c[0] for c in ssh.executees)   # séquence arrêtée


def test_verification_non_nulle_donne_echouee():
    etape = Etape("v", "V", "e",
                  commandes=(Commande("echo ok"),),
                  verification="test -f /absent")
    ssh = _SshSync(reponses=[(r"test -f /absent", 1, "", "manquant")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    moteur.executer("v")
    assert moteur.etat("v") == Etat.ECHOUEE


def test_sortie_de_la_verification_est_affichee_en_cas_de_succes():
    """La preuve pédagogique (hello-world, IP bannies…) doit remonter à l'écran."""
    etape = Etape("v", "V", "e",
                  commandes=(Commande("echo ok"),),
                  verification="docker run --rm hello-world")
    ssh = _SshSync(reponses=[(r"hello-world", 0, "Hello from Docker!", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    vues = []
    moteur.sortie.connect(lambda eid, t: vues.append(t))
    moteur.executer("v")
    assert moteur.etat("v") == Etat.REUSSIE
    assert any("Hello from Docker!" in t for t in vues)


def test_requiert_non_satisfait_refuse():
    a = Etape("a", "A", "e", commandes=(Commande("echo a"),))
    b = Etape("b", "B", "e", requiert=("a",), commandes=(Commande("echo b"),))
    ssh = _SshSync()
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)
    moteur.executer("b")
    assert moteur.etat("b") == Etat.A_FAIRE
    assert not any("echo b" in c[0] for c in ssh.executees)   # jamais exécutée


def test_requiert_satisfait_apres_reussite_du_prealable():
    a = Etape("a", "A", "e", commandes=(Commande("echo a"),))
    b = Etape("b", "B", "e", requiert=("a",), commandes=(Commande("echo b"),))
    ssh = _SshSync()
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)
    moteur.executer("a")
    assert moteur.etat("a") == Etat.REUSSIE
    moteur.executer("b")
    assert moteur.etat("b") == Etat.REUSSIE


def test_requiert_garde_auto_verifie_et_autorise_letape_dependante():
    """Une garde sans action (comme Dockge) est testée à la demande."""
    garde = Etape("dockge", "Dockge doit déjà tourner", "e", check="check-dockge")
    b = Etape("b", "B", "e", requiert=("dockge",), commandes=(Commande("echo b"),))
    ssh = _SshSync(reponses=[(r"check-dockge", 0, "", "")])
    moteur = _moteur(Parcours("p", "P", "d", (garde, b)), ssh)
    sorties = []
    moteur.sortie.connect(lambda _eid, texte: sorties.append(texte))

    moteur.executer("b")

    assert moteur.etat("dockge") == Etat.DEJA_FAIT
    assert moteur.etat("b") == Etat.REUSSIE
    assert [cmd for cmd, _ in ssh.executees] == ["check-dockge", "echo b"]
    assert any("Vérification automatique" in texte for texte in sorties)


def test_requiert_garde_auto_verifie_et_bloque_si_absente():
    garde = Etape("dockge", "Dockge doit déjà tourner", "e", check="check-dockge")
    b = Etape("b", "B", "e", requiert=("dockge",), commandes=(Commande("echo b"),))
    ssh = _SshSync(reponses=[(r"check-dockge", 1, "", "arrêté")])
    moteur = _moteur(Parcours("p", "P", "d", (garde, b)), ssh)

    moteur.executer("b")

    assert moteur.etat("dockge") == Etat.A_FAIRE
    assert moteur.etat("b") == Etat.A_FAIRE
    assert not any(cmd == "echo b" for cmd, _ in ssh.executees)


def test_requiert_etape_avec_commandes_reverifiee_avant_de_bloquer():
    """Un prérequis jamais vérifié mais déjà fait sur le serveur ne bloque plus :
    son check est rejoué, et ses commandes ne sont jamais lancées."""
    a = Etape("a", "Installer A", "e", check="check-a", commandes=(Commande("installer-a"),))
    b = Etape("b", "B", "e", requiert=("a",), commandes=(Commande("echo b"),))
    ssh = _SshSync(reponses=[(r"check-a", 0, "", "")])
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)

    moteur.executer("b")

    assert moteur.etat("a") == Etat.DEJA_FAIT
    assert moteur.etat("b") == Etat.REUSSIE
    assert not any("installer-a" in cmd for cmd, _ in ssh.executees)


def test_requiert_echoue_reverifie_puis_bloque_avec_titre_lisible():
    """Un prérequis rouge (échoué) est re-sondé ; toujours absent → blocage,
    message avec le titre de l'étape et non son identifiant."""
    a = Etape("etape_a", "Installer A", "e", check="check-a", commandes=(Commande("installer-a"),))
    b = Etape("b", "B", "e", requiert=("etape_a",), commandes=(Commande("echo b"),))
    ssh = _SshSync(reponses=[(r"check-a", 1, "", "absent")])
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)
    moteur._etats["etape_a"] = Etat.ECHOUEE
    sorties = []
    moteur.sortie.connect(lambda _eid, texte: sorties.append(texte))

    moteur.executer("b")

    assert moteur.etat("etape_a") == Etat.A_FAIRE
    assert moteur.etat("b") == Etat.A_FAIRE
    assert any("check-a" in cmd for cmd, _ in ssh.executees)
    assert not any(cmd in ("installer-a", "echo b") for cmd, _ in ssh.executees)
    blocage = [t for t in sorties if "Prérequis manquant" in t]
    assert blocage and "Installer A" in blocage[0] and "etape_a" not in blocage[0]


def test_requiert_manuelle_sans_check_reste_bloquante():
    """Sans check, rien ne prouve que le prérequis est fait : on bloque."""
    a = Etape("a", "Lire", "e", type="manuelle")
    b = Etape("b", "B", "e", requiert=("a",), commandes=(Commande("echo b"),))
    ssh = _SshSync()
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)

    moteur.executer("b")

    assert moteur.etat("b") == Etat.A_FAIRE
    assert ssh.executees == []


def test_verifier_tout_marque_deja_fait_et_a_faire():
    a = Etape("a", "A", "e", check="check-a")
    b = Etape("b", "B", "e", check="check-b")
    ssh = _SshSync(reponses=[(r"check-a", 0, "", ""), (r"check-b", 1, "", "")])
    moteur = _moteur(Parcours("p", "P", "d", (a, b)), ssh)
    moteur.verifier_tout()
    assert moteur.etat("a") == Etat.DEJA_FAIT
    assert moteur.etat("b") == Etat.A_FAIRE


# ============================================================================
#         SORTIE AU FIL DE L'EAU & DÉLAI (console qui ne se remplit plus
#         d'un coup à la fin — voir `_exec_commandes`, `core/parcours.py`)
# ============================================================================
def test_sortie_arrive_ligne_par_ligne_pas_en_un_bloc():
    """La réparation elle-même : avant, tout le texte d'une commande arrivait
    d'un seul coup à la fin (`run_async`) ; chaque ligne est maintenant sa
    propre émission (`stream`), dans l'ordre."""
    etape = Etape("m", "M", "e", commandes=(Commande("multi"),))
    ssh = _SshSync(reponses=[(r"multi", 0, "un\ndeux\ntrois", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    vues = []
    moteur.sortie.connect(lambda eid, t: vues.append(t))
    moteur.executer("m")
    assert vues == ["un", "deux", "trois"]
    assert moteur.etat("m") == Etat.REUSSIE


def test_commande_muette_echoue_apres_le_delai():
    """`stream()` n'a pas le timeout de `run()` : le moteur doit fournir le sien,
    sous peine de laisser l'étape « en cours » indéfiniment (pas de bouton Stop
    sur cette console)."""
    from PySide6.QtTest import QTest
    from conftest import StreamHandleFactice

    class _SshMuet:
        """Un flux qui ne dit jamais rien et ne se termine jamais tout seul."""

        def __init__(self):
            self.handle = StreamHandleFactice()

        def stream(self, cmd, input_data=None, interactif=False):
            return self.handle

    etape = Etape("m", "M", "e", commandes=(Commande("bloque", timeout=1),))
    ssh = _SshMuet()
    moteur = _moteur(_parcours_une_etape(etape), ssh)
    moteur.executer("m")
    assert moteur.etat("m") == Etat.EN_COURS

    for _ in range(40):  # jusqu'à ~2 s réelles, le temps que le délai (1 s) tombe
        if moteur.etat("m") != Etat.EN_COURS:
            break
        QTest.qWait(50)

    assert moteur.etat("m") == Etat.ECHOUEE
    assert ssh.handle._stoppe is True


# ============================================================================
#                           ÉTAPES SPÉCIALES
# ============================================================================
def test_action_speciale_inconnue_donne_echec_explicite():
    etape = Etape("sp", "Sp", "e", type="speciale", action_id="inexistante")
    ssh = _SshSync()
    moteur = _moteur(_parcours_une_etape(etape), ssh, actions={})
    moteur.executer("sp")
    assert moteur.etat("sp") == Etat.ECHOUEE


def test_action_speciale_connue_pilote_etat():
    etape = Etape("sp", "Sp", "e", type="speciale", action_id="ok")
    appels = []

    def action(engine, etp):
        appels.append(etp.etape_id)
        engine.marquer_reussie(etp.etape_id)

    moteur = _moteur(_parcours_une_etape(etape), _SshSync(), actions={"ok": action})
    moteur.executer("sp")
    assert appels == ["sp"]
    assert moteur.etat("sp") == Etat.REUSSIE


def test_etape_speciale_avec_check_deja_ok_execute_quand_meme_l_action():
    """Contraire de `test_check_ok_donne_deja_fait_sans_executer` pour une étape
    spéciale : son action peut avoir un effet local (ex. écrire le profil) que
    le check, purement distant, ne peut pas attester déjà à jour — un fichier
    serveur déjà non vide ne doit donc jamais faire sauter l'action sur
    « Lancer » (bug constaté le 19/08/2026 sur le chapitre dropbear)."""
    etape = Etape("sp", "Sp", "e", type="speciale", action_id="ok", check="test -s /deja/la")
    appels = []

    def action(engine, etp):
        appels.append(etp.etape_id)
        engine.marquer_reussie(etp.etape_id)

    ssh = _SshSync(reponses=[(r"test -s /deja/la", 0, "", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh, actions={"ok": action})
    moteur.executer("sp")
    assert appels == ["sp"]
    assert moteur.etat("sp") == Etat.REUSSIE


def test_etape_manuelle_cochee():
    etape = Etape("m", "M", "e", type="manuelle")
    moteur = _moteur(_parcours_une_etape(etape), _SshSync())
    moteur.cocher_manuelle("m", True)
    assert moteur.etat("m") == Etat.COCHEE
    moteur.cocher_manuelle("m", False)
    assert moteur.etat("m") == Etat.NON_VERIFIEE


def test_etape_manuelle_peut_etre_signalee_en_echec():
    """`marquer_echouee` n'est pas réservée aux étapes `speciale` : le bouton

    « Ça n'a pas marché » (modules/installation.py) l'appelle aussi pour une
    étape `manuelle` — sans ça, `aide_echec` n'a jamais l'occasion de s'afficher
    sur ce type d'étape (aucun autre chemin n'y mène : `executer()` court-circuite
    les étapes manuelles avant d'atteindre `_exec_verification`).
    """
    etape = Etape("m", "M", "e", type="manuelle")
    moteur = _moteur(_parcours_une_etape(etape), _SshSync())
    moteur.marquer_echouee("m", "Ça n'a pas marché.")
    assert moteur.etat("m") == Etat.ECHOUEE
    # Réversible : cocher « C'est fait » sort de l'échec, comme pour toute étape.
    moteur.cocher_manuelle("m", True)
    assert moteur.etat("m") == Etat.COCHEE


def test_etape_manuelle_avec_check_est_verifiable():
    etape = Etape(
        "m",
        "M",
        "e",
        type="manuelle",
        check="test -f /opt/stacks/paperless/compose.yaml",
    )
    ssh = _SshSync(reponses=[(r"paperless/compose\.yaml", 0, "", "")])
    moteur = _moteur(_parcours_une_etape(etape), ssh)

    moteur.verifier("m")

    assert moteur.etat("m") == Etat.DEJA_FAIT
    assert any("paperless/compose.yaml" in c[0] for c in ssh.executees)


# ============================================================================
#                                 REGISTRE
# ============================================================================
def test_charger_parcours_demo():
    charge = charger_parcours("demo")
    assert charge is not None
    parcours, fake_etat, fake_checks = charge
    assert parcours.parcours_id == "demo"
    assert len(parcours.etapes) == 7      # dont 2 étapes de voie (nano / vim)
    assert parcours.embranchement is not None
    assert fake_etat and fake_checks


def test_charger_parcours_inexistant_est_ignore():
    assert charger_parcours("__pas_un_parcours__") is None


def test_charger_tous_les_parcours_contient_demo():
    ids = [p.parcours_id for p, _e, _c in charger_tous_les_parcours()]
    assert "demo" in ids


# ============================================================================
#              GARDE-FOUS GLOBAUX — APPLIQUÉS À TOUS LES PARCOURS
# ============================================================================
_JETONS_TEST = {
    "__USER__": "yannis",
    "__HOST__": "192.168.1.50",
    "__STACKS_DIR__": "/opt/stacks",
    "__BACKUP_DIR__": "/srv/backups",
    "__OPENCLOUD_DATA_DIR__": "/srv/appdata/opencloud",
    "__NEXTCLOUD_DATA_DIR__": "/srv/appdata/nextcloud",
    "__SFTPGO_DATA_DIR__": "/srv/appdata/sftpgo",
    "__NAVIDROME_MUSIC_DIR__": "/srv/appdata/navidrome",
    "__MEDIATHEQUE_DIR__": "/srv/appdata/mediatheque",
    "__MARIADB_DATA_DIR__": "/srv/appdata/mariadb",
    "__REDIS_DATA_DIR__": "/srv/appdata/redis",
    "__MONGODB_DATA_DIR__": "/srv/appdata/mongodb",
    "__INFLUXDB_DATA_DIR__": "/srv/appdata/influxdb",
    "__ALEA__": "deadbeefdeadbeef",
}

# Commandes interdites dans toute l'appli (CLAUDE.md) + destructrices classiques.
_INTERDITS = [
    r"docker system prune",
    r"docker volume prune",
    r"\brm -r\b",
    r"\bmkfs\b",
    r"\bdd ",
]

_PARCOURS = charger_tous_les_parcours()


def _toutes_commandes(etape: Etape) -> list[str]:
    """Toute chaîne shell d'une étape (check, condition, vérif, commandes)."""
    textes = [etape.check, etape.condition, etape.verification]
    textes += [c.shell for c in etape.commandes]
    return [t for t in textes if t]


def _sub(texte: str) -> str:
    return substituer_jetons(texte, _JETONS_TEST)


def _toutes_chaines(etape: Etape) -> list[str]:
    """Tous les textes de l'étape pour recherche d'interdits."""
    textes = _toutes_commandes(etape)
    textes += [
        etape.explication, etape.essentiel, etape.aller_plus_loin,
        etape.aide_echec, etape.bilan,
    ]
    textes += [c.legende for c in etape.commandes]
    for bloc in etape.blocs:
        textes += [bloc.titre, bloc.destination, bloc.langage, bloc.explication, bloc.contenu]
    return [t for t in textes if t]


@pytest.mark.parametrize("parcours,_e,_c", _PARCOURS, ids=[p.parcours_id for p, _e, _c in _PARCOURS])
def test_au_plus_un_sudo_par_commande(parcours, _e, _c):
    for etape in parcours.etapes:
        for texte in _toutes_commandes(etape):
            n = len(re.findall(r"\bsudo\b", texte))
            assert n <= 1, f"{parcours.parcours_id}/{etape.etape_id} : {n} sudo dans « {texte} »"


@pytest.mark.parametrize("parcours,_e,_c", _PARCOURS, ids=[p.parcours_id for p, _e, _c in _PARCOURS])
def test_aucun_pipe_vers_sudo(parcours, _e, _c):
    for etape in parcours.etapes:
        for texte in _toutes_commandes(etape):
            assert not re.search(r"\|\s*sudo\b", texte), (
                f"{parcours.parcours_id}/{etape.etape_id} : pipe vers sudo incompatible "
                f"avec `sudo -S` dans « {texte} »"
            )


@pytest.mark.parametrize("parcours,_e,_c", _PARCOURS, ids=[p.parcours_id for p, _e, _c in _PARCOURS])
def test_aucune_commande_interdite(parcours, _e, _c):
    for etape in parcours.etapes:
        for texte in _toutes_chaines(etape):
            for motif in _INTERDITS:
                assert not re.search(motif, texte), (
                    f"{parcours.parcours_id}/{etape.etape_id} : commande interdite « {texte} »"
                )

@pytest.mark.parametrize("parcours,_e,_c", _PARCOURS, ids=[p.parcours_id for p, _e, _c in _PARCOURS])
def test_legende_une_ligne(parcours, _e, _c):
    for etape in parcours.etapes:
        for c in etape.commandes:
            if c.legende:
                assert "\n" not in c.legende, f"Légende multiligne dans {etape.etape_id}"


def test_constats_ont_une_reponse_fake_qui_n_attrape_rien_d_autre():
    """Chaque lecture avant / après a sa sortie factice ; et comme ces réponses
    passent AVANT les checks dans `FakeParcoursSsh.run`, aucune ne doit
    attraper un check, une condition, une vérification ou une commande."""
    constats = charger_fake_constats()
    motifs = [rx for rx, _m, _sans, _avec in constats]
    autres = []
    for parcours, _etat, _checks in charger_tous_les_parcours():
        for etape in parcours.etapes:
            autres += [(f"{parcours.parcours_id}/{etape.etape_id}", _sub(t))
                       for t in _toutes_commandes(etape)]
            if etape.constat:
                lecture = _sub(etape.constat)
                for forme in (lecture, reecrire_sudo(lecture)):
                    assert any(re.search(rx, forme) for rx in motifs), (
                        f"{parcours.parcours_id}/{etape.etape_id} : pas de réponse fake pour « {forme} »"
                    )
    for rx in motifs:
        pris = [ou for ou, cmd in autres if re.search(rx, cmd)]
        assert not pris, f"« {rx} » attrape aussi : {pris}"


def test_constat_est_une_lecture_courte_avec_sa_lecon():
    """Un constat ne doit rien changer (pas d'écriture, pas de redirection) et
    toujours dire comment lire la différence."""
    for parcours, _etat, _checks in charger_tous_les_parcours():
        for etape in parcours.etapes:
            if not etape.constat:
                assert not etape.constat_lecture, etape.etape_id
                continue
            assert etape.type == "commandes", etape.etape_id
            assert etape.constat_lecture.strip(), etape.etape_id
            assert not re.search(r"(^|[^2])>|\btee\b|\brm\b|\bsed -i", etape.constat), etape.etape_id


@pytest.mark.parametrize("parcours,fake_etat,fake_checks", _PARCOURS,
                         ids=[p.parcours_id for p, _e, _c in _PARCOURS])
def test_completude_fake(parcours, fake_etat, fake_checks):
    """Chaque commande d'un parcours a une réponse en --fake (anti-oubli)."""
    motifs = [rx for rx, _spec, _code in FIXTURES]
    motifs += [rx for rx, _m in fake_etat]
    motifs += [rx for rx, _m in fake_checks]
    for etape in parcours.etapes:
        for texte in _toutes_commandes(etape):
            cible = _sub(texte)
            assert any(re.search(rx, cible) for rx in motifs), (
                f"{parcours.parcours_id}/{etape.etape_id} : aucune réponse fake pour « {cible} »"
            )


# ============================================================================
#                               FAKE À ÉTAT
# ============================================================================
def test_fake_a_etat_check_bascule_apres_action():
    fake = FakeParcoursSsh(
        fake_etat=[(r"apt-get install -y htop", "htop_installe")],
        fake_checks=[(r"command -v htop", "htop_installe")],
    )
    # 1. check initial → marqueur absent → exit 1
    assert fake.run("command -v htop").exit_code == 1
    # 2. action → pose le marqueur (fixture apt réelle → exit 0)
    assert fake.run("sudo apt-get install -y htop").exit_code == 0
    assert "htop_installe" in fake.marqueurs()
    # 3. check à nouveau → marqueur présent → exit 0
    assert fake.run("command -v htop").exit_code == 0


def test_fake_a_etat_delegue_les_commandes_hors_parcours():
    fake = FakeParcoursSsh(fake_etat=[], fake_checks=[])
    # whoami est une fixture standard → délégué au FakeSshService interne.
    res = fake.run("whoami")
    assert res.exit_code == 0
    assert res.stdout.strip() != ""


# ============================================================================
#     ÉTAPE SPÉCIALE : LA VÉRIFICATION EST REJOUÉE APRÈS L'ACTION (02/01/2027)
# ============================================================================
def _etape_speciale_verifiee() -> Etape:
    return Etape("coffre", "Coffre", "e", type="speciale", action_id="agir",
                 verification="test -f /srv/preuve")


def test_speciale_reussie_seulement_si_la_verification_passe():
    ssh = _SshSync([(r"test -f /srv/preuve", 0, "", "")])
    moteur = _moteur(_parcours_une_etape(_etape_speciale_verifiee()), ssh,
                     actions={"agir": lambda m, e: m.marquer_reussie(e.etape_id)})
    moteur.executer("coffre")
    assert moteur.etat("coffre") == Etat.REUSSIE
    assert any("test -f /srv/preuve" in cmd for cmd, _ in ssh.executees)


def test_speciale_dont_la_verification_echoue_est_en_echec():
    """L'action dit « fini », mais le serveur ne montre rien : échec visible
    tout de suite, pas une réussite affichée à tort."""
    ssh = _SshSync([(r"test -f /srv/preuve", 1, "", "absent")])
    moteur = _moteur(_parcours_une_etape(_etape_speciale_verifiee()), ssh,
                     actions={"agir": lambda m, e: m.marquer_reussie(e.etape_id)})
    moteur.executer("coffre")
    assert moteur.etat("coffre") == Etat.ECHOUEE


def test_speciale_sans_verification_reste_reussie_tout_de_suite():
    ssh = _SshSync()
    etape = Etape("cle", "Clé", "e", type="speciale", action_id="agir")
    moteur = _moteur(_parcours_une_etape(etape), ssh,
                     actions={"agir": lambda m, e: m.marquer_reussie(e.etape_id)})
    moteur.executer("cle")
    assert moteur.etat("cle") == Etat.REUSSIE
    assert ssh.executees == []


# ============================================================================
#                AVANT / APRÈS : LECTURE `constat` (02/01/2027)
# ============================================================================
class _SshAvantApres(_SshSync):
    """Le constat répond « vide » tant que l'action n'a pas tourné, « plein » après."""

    def __init__(self, code_action=0):
        super().__init__()
        self.fait = False
        self._code_action = code_action

    def _resoudre(self, cmd):
        if cmd == "lire":
            return 0, ("plein" if self.fait else "vide"), ""
        if cmd == "agir":
            self.fait = True
            return self._code_action, "", ""
        return 0, "", ""


def _etape_constatee(**kw) -> Etape:
    return Etape("e", "E", "x", commandes=(Commande("agir"),), constat="lire",
                 constat_lecture="Regardez.", **kw)


def test_constat_lu_avant_puis_apres():
    ssh = _SshAvantApres()
    moteur = _moteur(_parcours_une_etape(_etape_constatee()), ssh)
    moteur.executer("e")
    assert moteur.etat("e") == Etat.REUSSIE
    assert moteur.constat("e") == {"avant": (0, "vide"), "apres": (0, "plein")}
    ordre = [cmd for cmd, _ in ssh.executees]
    assert ordre.index("lire") < ordre.index("agir") < len(ordre) - 1
    assert ordre[-1] == "lire"


def test_constat_apres_la_verification():
    ssh = _SshAvantApres()
    moteur = _moteur(_parcours_une_etape(_etape_constatee(verification="verifier")), ssh)
    moteur.executer("e")
    ordre = [cmd for cmd, _ in ssh.executees]
    assert ordre[-2:] == ["verifier", "lire"]
    assert moteur.constat("e")["apres"] == (0, "plein")


def test_constat_pas_d_apres_si_l_etape_echoue():
    ssh = _SshAvantApres(code_action=1)
    moteur = _moteur(_parcours_une_etape(_etape_constatee()), ssh)
    moteur.executer("e")
    assert moteur.etat("e") == Etat.ECHOUEE
    assert "apres" not in moteur.constat("e")


def test_constat_rate_ne_fait_pas_echouer_l_etape():
    """Une lecture en panne (connexion) ne change rien au sort de l'étape."""
    ssh = _SshSync([(r"^lire$", -1, "", "connexion perdue")])
    moteur = _moteur(_parcours_une_etape(_etape_constatee()), ssh)
    moteur.executer("e")
    assert moteur.etat("e") == Etat.REUSSIE
    assert moteur.constat("e") == {"avant": None, "apres": None}


def test_constat_avec_sudo_passe_le_mot_de_passe_sur_stdin():
    ssh = _SshSync()
    etape = Etape("e", "E", "x", commandes=(Commande("true"),),
                  constat="sudo ufw status verbose", constat_lecture="Regardez.")
    moteur = _moteur(_parcours_une_etape(etape), ssh, user="yannis", sudo="secret")
    moteur.executer("e")
    lectures = [(cmd, inp) for cmd, inp in ssh.executees if "ufw status verbose" in cmd]
    assert len(lectures) == 2
    assert all("secret" not in cmd and inp == "secret" for cmd, inp in lectures)


def test_constat_tronque_les_longues_sorties():
    longue = "\n".join(f"ligne {i}" for i in range(40))
    ssh = _SshSync([(r"^lire$", 0, longue, "")])
    moteur = _moteur(_parcours_une_etape(_etape_constatee()), ssh)
    moteur.executer("e")
    _code, texte = moteur.constat("e")["avant"]
    assert texte.splitlines()[-1] == "…"
    assert len(texte.splitlines()) == DeroulementParcours.CONSTAT_LIGNES_MAX + 1


def test_fake_constat_suit_le_marqueur():
    fake = FakeParcoursSsh(
        fake_etat=[(r"ufw --force enable", "ufw_actif")], fake_checks=[],
        fake_constats=[(r"ufw status verbose$", "ufw_actif", "Status: inactive", "Status: active")],
    )
    assert fake.run("sudo ufw status verbose").stdout == "Status: inactive"
    fake.run("sudo ufw --force enable")
    assert fake.run("sudo ufw status verbose").stdout == "Status: active"
