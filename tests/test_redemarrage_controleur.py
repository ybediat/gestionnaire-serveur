"""Régressions de la reprise manuelle de surveillance, sans widgets Qt."""

from ui.redemarrage_controleur import RedemarrageControleur


class _SshFactice:
    def __init__(self, connecte=False):
        self.connecte = connecte
        self.commandes = []

    def is_connected(self):
        return self.connecte

    def run_async(self, *args, **kwargs):
        self.commandes.append((args, kwargs))


class _ConfigFactice:
    def __init__(self, dropbear=True, host="192.0.2.10"):
        self.valeurs = {
            "host": host,
            "port": 22,
            "dropbear_port": 2222 if dropbear else 0,
            "dropbear_key_path": "cle" if dropbear else "",
        }

    def get(self, cle):
        return self.valeurs.get(cle, "")


def _controleur(ssh=None, config=None):
    return RedemarrageControleur(
        ssh=ssh or _SshFactice(),
        config=config or _ConfigFactice(),
        evenement=lambda *_args: None,
        reconnecter=lambda: True,
        fake=True,
    )


def test_reprendre_attente_relance_les_sondes_sans_envoyer_reboot():
    ssh = _SshFactice()
    controleur = _controleur(ssh=ssh)
    messages = []
    sondes = []
    controleur._emettre = lambda niveau, texte: messages.append((niveau, texte))
    controleur._planifier_sonde = sondes.append

    lance = controleur.reprendre_attente()

    assert lance is True
    assert controleur.en_cours() is True
    assert controleur._phase == "retour"
    assert controleur._tenter_deverrouillage is True
    assert sondes == [0]
    assert ssh.commandes == []
    assert "aucun redémarrage" in messages[-1][1]


def test_reprendre_attente_ne_double_pas_une_surveillance_en_cours():
    controleur = _controleur()
    controleur._en_cours = True
    sondes = []
    controleur._planifier_sonde = sondes.append

    lance = controleur.reprendre_attente()

    assert lance is False
    assert sondes == []


def test_reprendre_attente_refuse_si_deja_connecte():
    controleur = _controleur(ssh=_SshFactice(connecte=True))
    sondes = []
    controleur._planifier_sonde = sondes.append

    lance = controleur.reprendre_attente()

    assert lance is False
    assert controleur.en_cours() is False
    assert sondes == []


def test_reprendre_attente_refuse_sans_hote_configure():
    controleur = _controleur(config=_ConfigFactice(host=""))
    sondes = []
    controleur._planifier_sonde = sondes.append

    lance = controleur.reprendre_attente()

    assert lance is False
    assert controleur.en_cours() is False
    assert sondes == []


def test_reprise_reussie_ne_dit_pas_redemarre_dans_l_historique():
    evenements = []
    controleur = _controleur()
    controleur._evenement = lambda *args: evenements.append(args)
    controleur._emettre = lambda *_: None
    controleur._planifier_sonde = lambda _delai: None
    controleur._reconnecter = lambda: True

    controleur.reprendre_attente()
    controleur._reussir()

    assert evenements == [("redemarrage", "Retour du serveur constaté", "reussite")]
    assert controleur._reprise is False


class _Signal:
    def __init__(self):
        self.rappels = []

    def connect(self, f):
        self.rappels.append(f)

    def disconnect(self, f):
        self.rappels.remove(f)


def test_reconnexion_qui_echoue_toujours_s_arrete_avec_la_raison():
    """Port ouvert mais SSH refusé à chaque fois : avant le 24/12/2026 la
    séquence relançait l'attente sans fin. Elle s'arrête désormais au 3e
    échec d'affilée, en donnant la raison."""
    from ui.redemarrage_controleur import _MAX_ECHECS_RECONNEXION

    ssh = _SshFactice()
    ssh.state_changed = _Signal()
    controleur = _controleur(ssh=ssh)
    messages, sondes, historique = [], [], []
    controleur._emettre = lambda niveau, texte: messages.append((niveau, texte))
    controleur._planifier_sonde = sondes.append
    controleur._evenement = lambda *args: historique.append(args)
    controleur.reprendre_attente()

    for _ in range(_MAX_ECHECS_RECONNEXION):
        controleur._sur_retour_ssh()
        controleur._on_etat_reconnexion("erreur: Authentification refusée.")

    assert controleur.en_cours() is False
    assert ssh.state_changed.rappels == []
    assert any("(Authentification refusée.)" in t for _n, t in messages)
    assert messages[-1][0] == "probleme"
    assert "Authentification refusée." in messages[-1][1]
    assert historique[-1][2] == "probleme"


def test_raison_echec_reconnexion():
    from ui.redemarrage_controleur import raison_echec_reconnexion

    assert raison_echec_reconnexion("erreur: Clé introuvable") == "Clé introuvable"
    assert raison_echec_reconnexion("erreur") == ""
    assert raison_echec_reconnexion("connecté") == ""


# ============================================================================
#     SONDES PAR BANNIÈRE SSH (24/12/2026)
# ============================================================================
import socket  # noqa: E402
import threading  # noqa: E402

from core.ssh import (  # noqa: E402
    SONDE_DROPBEAR,
    SONDE_RIEN,
    SONDE_SSH,
    sonde_ssh,
    type_banniere_ssh,
)


def test_type_banniere_ssh():
    assert type_banniere_ssh("SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13") == SONDE_SSH
    assert type_banniere_ssh("SSH-2.0-dropbear_2025.89\r") == SONDE_DROPBEAR
    assert type_banniere_ssh("SSH-2.0-DROPBEAR") == SONDE_DROPBEAR
    assert type_banniere_ssh("HTTP/1.1 400 Bad Request") == SONDE_RIEN
    assert type_banniere_ssh("") == SONDE_RIEN


def _serveur_local(reponse: bytes):
    """Écoute sur 127.0.0.1, envoie `reponse` (ou rien) puis ferme."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def servir():
        try:
            conn, _ = srv.accept()
            with conn:
                if reponse:
                    conn.sendall(reponse)
        finally:
            srv.close()

    fil = threading.Thread(target=servir, daemon=True)
    fil.start()
    return srv.getsockname()[1], fil


def test_sonde_ssh_lit_la_banniere():
    port, fil = _serveur_local(b"SSH-2.0-dropbear_2025.89\r\n")
    assert sonde_ssh("127.0.0.1", port, timeout=1.0) == SONDE_DROPBEAR
    fil.join(2)
    port, fil = _serveur_local(b"SSH-2.0-OpenSSH_9.6\r\n")
    assert sonde_ssh("127.0.0.1", port, timeout=1.0) == SONDE_SSH
    fil.join(2)


def test_port_ouvert_sans_banniere_ssh_ne_compte_pas():
    """Un pare-feu qui accepte tout (ou un autre service) n'est pas le serveur."""
    port, fil = _serveur_local(b"")
    assert sonde_ssh("127.0.0.1", port, timeout=0.5) == SONDE_RIEN
    fil.join(2)


def test_sonde_ssh_port_ferme():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert sonde_ssh("127.0.0.1", port, timeout=0.5) == SONDE_RIEN


def _sonder_en_direct(controleur):
    """Exécute la sonde dans ce thread et rend ce qu'elle a émis."""
    import ui.redemarrage_controleur as rc

    recu = []
    controleur._sonde_faite = type("S", (), {"emit": lambda _s, *a: recu.append(a)})()
    ancien = rc.threading.Thread

    class _Direct:
        def __init__(self, target, args=(), daemon=None):
            self._t, self._args = target, args

        def start(self):
            self._t(*self._args)

        def join(self, _delai=None):
            pass

    rc.threading.Thread = _Direct
    try:
        controleur._lancer_sonde()
    finally:
        rc.threading.Thread = ancien
    return recu[-1]


def test_port_22_qui_ne_parle_pas_ssh_laisse_sonder_dropbear(monkeypatch):
    """Cas du 24/12/2026 : le port 22 « répond » (réseau tiers) mais sans
    bannière SSH ; dropbear répond sur 2222 → la passphrase doit être demandée."""
    import ui.redemarrage_controleur as rc

    reponses = {("203.0.113.5", 22): SONDE_RIEN, ("203.0.113.5", 2222): SONDE_DROPBEAR}
    monkeypatch.setattr(rc, "sonde_ssh", lambda h, p, timeout=0: reponses.get((h, p), SONDE_RIEN))
    config = _ConfigFactice(host="203.0.113.5")
    controleur = _controleur(config=config)
    controleur._planifier_sonde = lambda _d: None
    controleur._emettre = lambda *_a: None
    controleur.reprendre_attente()
    assert _sonder_en_direct(controleur) == ("retour", False, True, "203.0.113.5")


def test_dropbear_vu_sur_l_adresse_de_repli(monkeypatch):
    import ui.redemarrage_controleur as rc

    reponses = {("192.168.1.10", 2222): SONDE_DROPBEAR}
    monkeypatch.setattr(rc, "sonde_ssh", lambda h, p, timeout=0: reponses.get((h, p), SONDE_RIEN))
    config = _ConfigFactice(host="203.0.113.5")
    config.valeurs["alt_host"] = "192.168.1.10"
    controleur = _controleur(config=config)
    controleur._planifier_sonde = lambda _d: None
    controleur._emettre = lambda *_a: None
    controleur.reprendre_attente()
    assert _sonder_en_direct(controleur) == ("retour", False, True, "192.168.1.10")


def test_changer_de_serveur_arrete_la_surveillance():
    ssh = _SshFactice()
    ssh.state_changed = _Signal()
    controleur = _controleur(ssh=ssh)
    controleur._planifier_sonde = lambda _d: None
    messages = []
    controleur._emettre = lambda n, t: messages.append(t)
    controleur.reprendre_attente()
    controleur.abandonner()
    assert controleur.en_cours() is False
    assert "changement de serveur" in messages[-1]
    controleur.abandonner()   # sans séquence : ne fait rien
