"""Tests du contrat `stream(cmd, input_data=None)` (brique 22).

`apt-get dist-upgrade` dure des minutes : il faut sa sortie EN DIRECT, donc un
flux ; et il faut lui passer un mot de passe sudo, donc une entrée standard.
Ces tests verrouillent la rétrocompatibilité de la signature (aucun appelant
existant n'a été touché) et le fait que les deux services l'exposent
identiquement, `FakeSshService` ignorant l'entrée comme le fait déjà son `run`.

Aucun widget n'est construit : on inspecte les signatures et la table de
fixtures, pas l'interface.
"""
import inspect
import re

from core import apt
from core.fake_fixtures import FIXTURES, reinitialiser_etat
from core.parcours_fake import FakeParcoursSsh
from core.ssh import FakeSshService, SshService, StreamHandle


def _params(fn):
    return list(inspect.signature(fn).parameters)


def test_les_trois_services_ont_la_meme_signature():
    # `interactif` a été ajouté par la brique 23, après `input_data`.
    for service in (SshService, FakeSshService, FakeParcoursSsh):
        assert _params(service.stream) == [
            "self", "cmd", "input_data", "interactif"
        ], service


def test_input_data_est_optionnel():
    """Rétrocompatibilité : tous les appels historiques `stream(cmd)` valent encore."""
    for service in (SshService, FakeSshService, FakeParcoursSsh):
        params = inspect.signature(service.stream).parameters
        assert params["input_data"].default is None, service
        assert params["interactif"].default is False, service


def test_stream_reel_ouvre_sans_pty_avec_entree_standard():
    """SÉCURITÉ : avec un pty, le terminal ré-affiche le mot de passe sudo.

    On lit la source plutôt que d'ouvrir une vraie session SSH (impossible en
    test) : ce qui compte est que `get_pty()` reste conditionnel.
    """
    source = inspect.getsource(SshService.stream)
    assert "if input_data is None:" in source
    assert re.search(r"if input_data is None:\s*\n\s*channel\.get_pty\(\)", source)
    assert "shutdown_write()" in source


def test_journal_ne_trace_que_la_commande():
    """Le mot de passe passe par stdin : il ne doit jamais atteindre le journal."""
    source = inspect.getsource(SshService.stream)
    traces = re.findall(r"journal\.\w+\(([^)]*)\)", source)
    assert traces
    for trace in traces:
        assert "input_data" not in trace
        assert "payload" not in trace


# ---------------------------------------------- table de fixtures (mode fake)
def _match(cmd: str):
    """Résolution d'une commande par le service factice (effets d'état compris)."""
    return FakeSshService._match(cmd)


def _regex(cmd: str):
    """Quelle regex de la table capte cette commande ? (None si aucune)."""
    for pattern, _spec, _code in FIXTURES:
        if re.search(pattern, cmd):
            return pattern
    return None


def test_les_commandes_apt_ont_toutes_une_fixture():
    """Convention CLAUDE.md : toute nouvelle commande serveur a sa réponse factice."""
    securite = apt.build_upgrade_securite_cmd([
        apt.PaquetApt("openssl", "1", "2", "noble-security")
    ])
    for cmd in (apt.build_etat_cmd(), apt.build_liste_cmd(),
                "sudo -S -p '' " + apt.build_update_cmd()[len("sudo "):],
                "sudo -S -p '' " + apt.build_upgrade_cmd()[len("sudo "):],
                "sudo -S -p '' " + securite[len("sudo "):]):
        trouve, corps, code = _match(cmd)
        assert trouve, cmd
        assert _regex(cmd) is not None, cmd
        assert code == 0
        assert corps, cmd
    reinitialiser_etat()


def test_les_fixtures_apt_sont_coherentes_entre_elles():
    """12 paquets dont 4 de sécurité, dans l'état ET dans la liste détaillée."""
    reinitialiser_etat()
    etat = apt.parse_etat(_match(apt.build_etat_cmd())[1])
    paquets = apt.parse_liste(_match(apt.build_liste_cmd())[1])
    assert (etat.total, etat.securite) == (12, 4)
    assert len(paquets) == 12
    assert sum(1 for p in paquets if p.securite) == 4


def test_bascule_d_etat_apres_un_dist_upgrade():
    """Le fake a un EFFET : sinon la démo se contredit d'un cadre à l'autre."""
    reinitialiser_etat()
    assert apt.parse_etat(_match(apt.build_etat_cmd())[1]).total == 12
    _match("sudo -S -p '' " + apt.build_upgrade_cmd()[len("sudo "):])
    apres = apt.parse_etat(_match(apt.build_etat_cmd())[1])
    assert apres.total == 0
    assert apres.reboot is True          # une MAJ de noyau laisse ça derrière elle
    reinitialiser_etat()


def test_mise_a_jour_securite_ne_bascule_pas_tout_a_jour():
    reinitialiser_etat()
    paquets = apt.parse_liste(_match(apt.build_liste_cmd())[1])
    cmd = apt.build_upgrade_securite_cmd([p for p in paquets if p.securite])
    _match("sudo -S -p '' " + cmd[len("sudo "):])
    apres = apt.parse_etat(_match(apt.build_etat_cmd())[1])
    assert (apres.total, apres.securite) == (8, 0)
    liste_apres = apt.parse_liste(_match(apt.build_liste_cmd())[1])
    assert len(liste_apres) == 8
    assert not any(p.securite for p in liste_apres)
    reinitialiser_etat()


def test_la_simulation_ne_bascule_pas_l_etat():
    """`apt-get -s` ne change rien sur le serveur : le fake non plus."""
    reinitialiser_etat()
    _match(apt.build_liste_cmd())
    _match("sudo -S -p '' apt-get update")
    assert apt.parse_etat(_match(apt.build_etat_cmd())[1]).total == 12
    reinitialiser_etat()


def test_les_regex_apt_des_parcours_restent_atteignables():
    """Non-régression : les fixtures des parcours 13/14 ne sont pas captées."""
    reinitialiser_etat()
    for cmd, attendu in (
        ("sudo -S -p '' apt-get update", "Hit:1"),
        ("sudo -S -p '' apt-get -y upgrade", "Calculating upgrade"),
        ("sudo -S -p '' apt-get install -y docker-ce", "docker-ce"),
        ("sudo -S -p '' apt-get install -y fail2ban", "fail2ban"),
    ):
        _trouve, corps, code = _match(cmd)
        assert code == 0, cmd
        assert attendu in corps, cmd
    reinitialiser_etat()


# ============================================================================
#            ARRÊT DES FLUX HORS BOUCLE D'ÉVÉNEMENTS (non-régression)
# ============================================================================
# `stream` démarre un vrai QThread. Sa terminaison passe normalement par
# `reader.done → thread.quit`, une connexion *queued* vers le thread de
# l'interface : sans boucle d'événements pour la délivrer, le thread tourne
# indéfiniment et sa destruction fait planter Qt (`qFatal` → 0xC0000409). Ça
# faisait sortir toute la suite pytest en erreur alors que tous les tests
# passaient, et ça tuait aussi l'application fermée pendant un suivi `-f`.
def test_attendre_fin_termine_vraiment_le_thread():
    service = FakeSshService()
    handle = service.stream("uname -a")
    assert handle.attendre_fin() is True
    assert handle._thread.isFinished() is True


def test_attendre_fin_interrompt_meme_un_suivi_sans_fin():
    """Un `-f` boucle jusqu'à `stop()` : il doit quand même se laisser attendre."""
    service = FakeSshService()
    handle = service.stream("docker logs -f nextcloud")
    assert handle.attendre_fin() is True
    assert handle._thread.isFinished() is True


def test_attendre_fin_est_idempotent():
    service = FakeSshService()
    handle = service.stream("uname -a")
    assert handle.attendre_fin() is True
    assert handle.attendre_fin() is True


def test_attendre_fin_sans_thread_ne_leve_pas():
    """Flux avorté (service non connecté) : pas de QThread, rien à attendre."""
    handle = StreamHandle()
    assert handle.attendre_fin() is True


def test_attendre_fin_des_flux_arrete_tous_les_flux():
    """C'est ce que `main.py` appelle après `app.exec()`.

    On vérifie les THREADS, pas `has_live_streams()` : le registre est vidé par
    `thread.finished → store.discard`, une connexion queued qu'aucune boucle
    d'événements ne délivre ici. Sans conséquence — ce qui fait planter Qt,
    c'est un thread encore en cours, pas une référence de trop.
    """
    service = FakeSshService()
    handles = [service.stream("docker logs -f nextcloud"),
               service.stream("docker logs -f postgres")]
    service.attendre_fin_des_flux()
    for handle in handles:
        assert handle._thread.isFinished() is True


def test_les_deux_services_exposent_l_attente():
    for service in (SshService, FakeSshService):
        assert _params(service.attendre_fin_des_flux) == ["self", "timeout_ms"], service
