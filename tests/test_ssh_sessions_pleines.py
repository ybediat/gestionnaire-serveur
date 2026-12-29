"""Connexion SSH pleine (27/12/2026) : « ChannelException(2, 'Connect failed') ».

sshd refuse une commande de plus quand les 10 places de la connexion sont
prises. Une commande abandonnée après son délai garde la sienne tant qu'elle
vit sur le serveur : on arrête donc les lectures, et on explique le refus.
"""
import socket

import paramiko
import pytest

import core.ssh as cs


class _Canal:
    remote_chanid = 7

    def __init__(self):
        self.envoyes, self.ferme = [], False
        self.closed = False
        self.obeit = True           # False : sshd ignore la demande (root)
        self.transport = self

    def _send_user_message(self, message):
        self.envoyes.append(message.asbytes())

    def exit_status_ready(self):
        return self.obeit and bool(self.envoyes)

    def close(self):
        self.ferme = True


class _Sortie:
    def __init__(self):
        self.channel = _Canal()

    def read(self):
        raise socket.timeout()


class _Client:
    def __init__(self, erreur=None):
        self.erreur, self.sortie = erreur, _Sortie()

    def get_transport(self):
        return type("T", (), {"is_active": lambda _s: True})()

    def exec_command(self, _cmd, timeout=None):
        if self.erreur:
            raise self.erreur
        return None, self.sortie, None


@pytest.fixture
def lignes(monkeypatch):
    recues = []
    monkeypatch.setattr(cs.time, "sleep", lambda _s: None)
    for genre in ("err", "info", "cmd", "log"):
        monkeypatch.setattr(cs.journal, genre, lambda *a: recues.append(str(a[-1])))
    return recues


def _service(client):
    service = cs.SshService()
    service._client, service._connected = client, True
    return service


def test_refus_du_serveur_explique_et_marque_non_envoye(lignes):
    service = _service(_Client(paramiko.ChannelException(2, "Connect failed")))
    service._commandes_abandonnees.append("du -sh /srv")
    resultat = service.run("docker ps")
    assert resultat.exit_code == -1 and resultat.non_envoyee
    assert resultat.stderr == cs.MSG_TROP_DE_COMMANDES
    texte = "\n".join(lignes)
    assert "Connect failed" not in texte and "ChannelException" not in texte
    assert "du -sh /srv" in texte                   # le coupable est nommé
    lignes.clear()
    service.run("docker ps")
    assert "du -sh /srv" not in "\n".join(lignes)   # une fois par minute
    assert service._commandes_en_cours == {}


@pytest.mark.parametrize("cmd,auto,tuee", [
    ("docker stats --no-stream --format '{{json .}}'", False, True),
    ("cat /proc/uptime", True, True),
    ("docker compose up -d", False, False),
    ("docker ps; rm fichier", False, False),
    ("docker ps\ndocker rm web", False, False),
])
def test_delai_depasse_n_arrete_que_les_lectures(lignes, cmd, auto, tuee):
    client = _Client()
    service = _service(client)
    resultat = service.run(cmd, timeout=1, auto=auto)
    canal = client.sortie.channel
    assert resultat.exit_code == -1 and not resultat.non_envoyee
    assert canal.ferme is tuee and bool(canal.envoyes) is tuee
    assert service._commandes_abandonnees == ([] if tuee else [cmd])
    if tuee:
        assert b"signal" in canal.envoyes[0] and b"KILL" in canal.envoyes[0]


def test_arret_refuse_par_le_serveur_compte_la_place_comme_perdue(lignes, monkeypatch):
    """Connexion root : sshd ignore la demande d'arrêt sans le dire."""
    client = _Client()
    client.sortie.channel.obeit = False
    monkeypatch.setattr(cs._tuer_commande, "__defaults__", (0.0,))
    service = _service(client)
    resultat = service.run("docker ps", timeout=1)
    assert resultat.stderr == cs.message_delai_depasse(1)
    assert service._commandes_abandonnees == ["docker ps"]
    assert len(service._file._penalites) == 1


def test_en_root_seules_les_lectures_sont_bornees(lignes, monkeypatch):
    service, envoyees = _service(_Client()), []
    service._est_root = True

    def ouvrir(_client, cmd, _timeout):
        envoyees.append(cmd)
        raise OSError("arrêt du test")

    monkeypatch.setattr(service, "_ouvrir_commande", ouvrir)
    service.run("echo 'a b'", timeout=60, auto=True)
    service.run("docker compose up -d")
    assert envoyees[0].startswith('timeout -s KILL 300 "$SHELL" -c ')
    assert envoyees[1] == "docker compose up -d"


# ------------------------------------------------ enregistrement de l'état
def _controleur(monkeypatch, resultats):
    """Contrôleur réel, réduit à ce que touche l'envoi."""
    import ui.etat_serveur_controleur as ec

    class _Minuterie:
        def __init__(self):
            self.delais = []

        def start(self, ms=None):
            self.delais.append(ms)

        def stop(self):
            pass

    c = ec.EtatServeurControleur.__new__(ec.EtatServeurControleur)
    c._minuterie, c._minuterie_reprise = _Minuterie(), _Minuterie()
    c._envois_rates, c._a_repousser, c._echec_signale = 0, False, False
    c._ecriture_en_cours, c._conflit_vu = True, False
    c._toujours_valable = lambda _g: True
    c.signales = []
    c._evenement = lambda *a: c.signales.append(a)
    for code in resultats:
        c._apres_ecriture(cs.CommandResult(code, "", "", 0.0), 1, None, False)
    return c, ec


def test_etat_du_serveur_retente_puis_signale(monkeypatch):
    c, ec = _controleur(monkeypatch, [-1] * 3)
    assert c._minuterie_reprise.delais == [d * 1000 for d in ec.DELAIS_NOUVEL_ENVOI]
    assert c.signales == []
    c._apres_ecriture(cs.CommandResult(-1, "", "", 0.0), 1, None, False)
    assert len(c.signales) == 1
    c._planifier()                       # nouveau changement : essais remis à zéro
    assert c._envois_rates == 0
