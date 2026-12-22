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
