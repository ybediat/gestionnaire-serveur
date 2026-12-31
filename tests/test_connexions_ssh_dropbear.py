"""Connexions SSH et Dropbear (diagnostic du 25/12/2026).

Constats de départ : Dropbear répondait à `ssh -p 2222` mais l'appli attendait
sans rien dire ; et une clé refusée ou périmée n'était pas annoncée comme telle.
"""
import socket
import threading

import paramiko
import pytest

import ui.redemarrage_controleur as rc
from core import deverrouillage as dv
from core.cles_hote import index_hote, magasin_normalise
from core.cles_ssh import CleLocaleInutilisable, charger_cle_privee
from core.ssh import (
    SONDE_DROPBEAR, SONDE_RIEN, SONDE_SSH, SshService, _KnownHostsStore, _message_echec_connexion,
    est_echec_auth,
)
from tests.test_redemarrage_controleur import (
    _ConfigFactice, _controleur, _sonder_en_direct, _SshFactice,
)

PUBLIQUE, LOCALE = "203.0.113.5", "192.168.1.10"


# ------------------------------------------------- index des clés d'hôte
def test_index_identique_quel_que_soit_le_port():
    assert index_hote("serveur", 22) == "serveur:22"
    assert index_hote("[serveur]:2222", 2222) == "serveur:2222"
    assert index_hote("[2001:db8::1]:2222", 2222) == "2001:db8::1:2222"


def test_anciens_index_repris():
    lue, tofu = {"cles": []}, {"type": "t", "key": "k"}
    assert magasin_normalise({"[h]:2222:2222": tofu}) == {"h:2222": tofu}
    assert magasin_normalise({"[h]:2222:2222": tofu, "h:2222": lue}) == {"h:2222": lue}
    assert magasin_normalise(None) == {}


# ---------------------------------------- vrai échange SSH, serveur local
class _Serveur(paramiko.ServerInterface):
    def __init__(self, autorisee):
        self._autorisee = autorisee

    def get_allowed_auths(self, _utilisateur):
        return "publickey"

    def check_auth_publickey(self, _utilisateur, cle):
        return (paramiko.AUTH_SUCCESSFUL if cle.get_base64() == self._autorisee
                else paramiko.AUTH_FAILED)


@pytest.fixture
def cle_hote():
    return paramiko.ECDSAKey.generate()


@pytest.fixture
def cle_pc(tmp_path):
    cle = paramiko.RSAKey.generate(2048)
    chemin = tmp_path / "id_rsa"
    cle.write_private_key_file(str(chemin))
    return str(chemin), cle.get_base64()


@pytest.fixture
def servir(cle_hote):
    """Lance un petit serveur SSH local ; rend son port."""
    ouverts = []

    def lancer(autorisee):
        ecoute = socket.socket()
        ecoute.bind(("127.0.0.1", 0))
        ecoute.listen(5)
        ouverts.append(ecoute)

        def accepter():
            while True:
                try:
                    prise, _ = ecoute.accept()
                except OSError:
                    return
                transport = paramiko.Transport(prise)
                ouverts.append(transport)
                transport.add_server_key(cle_hote)
                try:
                    transport.start_server(server=_Serveur(autorisee))
                except (paramiko.SSHException, EOFError, OSError):
                    # Le client (cle_presentee) raccroche dès la clé lue : selon
                    # le moment, le serveur voit une fin propre (EOFError) ou une
                    # connexion coupée net (ConnectionResetError, un OSError).
                    # Sans ce dernier cas, ce fil s'arrêtait et la connexion
                    # suivante n'avait plus de réponse (échec intermittent).
                    pass

        threading.Thread(target=accepter, daemon=True).start()
        return ecoute.getsockname()[1]

    yield lancer
    for objet in ouverts:
        objet.close()


def _service(port, chemin, magasin, **kw):
    return dv.Deverrouillage(dv.CibleDeverrouillage("127.0.0.1", port, "root", chemin),
                             magasin, **kw)


@pytest.fixture
def magasin(tmp_path):
    return dv._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))


def test_cle_lue_sur_le_serveur_acceptee_sans_question(servir, cle_hote, cle_pc, magasin):
    """La clé épinglée sert vraiment sur le port 2222 (jamais le cas avant)."""
    port = servir(cle_pc[1])
    dv.epingler_cles_hote(["127.0.0.1"], port, [(cle_hote.get_name(), cle_hote.get_base64())],
                          magasin)
    service = _service(port, cle_pc[0], magasin)
    assert service.verifier_acces() == (True, "")
    assert service.cle_inconnue is None


def test_cle_du_pc_refusee_dite_clairement(servir, cle_hote, cle_pc, magasin):
    """Clé RSA refusée : paramiko répondait « Invalid key »."""
    port = servir("une autre clé")
    dv.epingler_cles_hote(["127.0.0.1"], port, [(cle_hote.get_name(), cle_hote.get_base64())],
                          magasin)
    service = _service(port, cle_pc[0], magasin)
    ok, message = service.verifier_acces()
    assert not ok and service.refus == dv.REFUS_CLE_PC
    assert "refuse la clé SSH de ce PC (id_rsa)" in message


def test_cle_hote_perimee_dite_clairement(servir, cle_pc, magasin):
    port = servir(cle_pc[1])
    perimee = paramiko.ECDSAKey.generate()
    dv.epingler_cles_hote(["127.0.0.1"], port, [(perimee.get_name(), perimee.get_base64())],
                          magasin)
    service = _service(port, cle_pc[0], magasin)
    ok, message = service.verifier_acces()
    assert not ok and service.refus == dv.REFUS_CLE_HOTE
    assert "n'est pas celle attendue" in message


def test_fichier_de_cle_absent(tmp_path, magasin):
    service = _service(2222, str(tmp_path / "absente"), magasin)
    ok, message = service.verifier_acces()
    assert not ok and service.refus == dv.REFUS_CLE_LOCALE
    assert "introuvable sur ce PC" in message


def test_connexion_normale_refus_rsa_reconnu(servir, cle_pc, tmp_path):
    service = SshService()
    service._known_hosts = _KnownHostsStore(str(tmp_path / "kh.json"))
    port = servir("une autre clé")
    with pytest.raises(Exception) as info:
        service._do_connect("127.0.0.1", port, "moi", cle_pc[0], None)
    assert est_echec_auth(info.value)
    assert "Authentification refusée" in _message_echec_connexion(info.value)


def test_machine_attendue(servir, cle_hote, tmp_path):
    service = SshService()
    service._known_hosts = _KnownHostsStore(str(tmp_path / "kh.json"))
    port = servir("x")
    adresses = [(PUBLIQUE, 22), ("127.0.0.1", port)]
    assert service.machine_attendue("127.0.0.1", port, adresses) is None     # rien de connu
    service._known_hosts.ajouter(f"{PUBLIQUE}:22", cle_hote.get_name(), cle_hote.get_base64())
    assert service.machine_attendue("127.0.0.1", port, adresses) is True
    service._known_hosts.ajouter(f"{PUBLIQUE}:22", cle_hote.get_name(), "autre")
    assert service.machine_attendue("127.0.0.1", port, adresses) is False


@pytest.mark.parametrize("fabrique", ["rsa", "ed25519"])
def test_cle_protegee_par_une_phrase(tmp_path, fabrique):
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

    cle = (rsa.generate_private_key(65537, 2048) if fabrique == "rsa"
           else ed25519.Ed25519PrivateKey.generate())
    chemin = tmp_path / "cle"
    chemin.write_bytes(cle.private_bytes(s.Encoding.PEM, s.PrivateFormat.OpenSSH,
                                         s.BestAvailableEncryption("phrasé".encode())))
    assert charger_cle_privee(str(chemin), "phrasé").can_sign()
    for fausse in ("autre", None):
        with pytest.raises(CleLocaleInutilisable):
            charger_cle_privee(str(chemin), fausse)


# ------------------------------------------------- où l'appli cherche
def _surveiller(monkeypatch, reponses, config, ssh=None):
    monkeypatch.setattr(rc, "sonde_ssh", lambda h, p, timeout=0: reponses.get((h, p), SONDE_RIEN))
    controleur = _controleur(ssh=ssh, config=config)
    controleur._planifier_sonde = lambda _d: None
    controleur._emettre = lambda *_a: None
    controleur.reprendre_attente()
    return controleur


def test_dropbear_cherche_aussi_sur_l_adresse_publique(monkeypatch):
    """Adresse du déverrouillage réglée sur l'IP locale, PC hors de chez lui."""
    config = _ConfigFactice(host=PUBLIQUE)
    config.valeurs["dropbear_host"] = LOCALE
    controleur = _surveiller(monkeypatch, {(PUBLIQUE, 2222): SONDE_DROPBEAR}, config)
    assert _sonder_en_direct(controleur) == ("retour", False, True, PUBLIQUE)


def test_dropbear_passe_avant_une_autre_machine_en_ssh(monkeypatch):
    """Une vieille machine répond en SSH à l'adresse locale (24/12/2026)."""
    config = _ConfigFactice(host=PUBLIQUE)
    config.valeurs["alt_host"] = LOCALE
    controleur = _surveiller(
        monkeypatch, {(LOCALE, 22): SONDE_SSH, (PUBLIQUE, 2222): SONDE_DROPBEAR}, config)
    assert _sonder_en_direct(controleur) == ("retour", False, True, PUBLIQUE)


def test_autre_machine_en_ssh_ignoree(monkeypatch):
    ssh = _SshFactice()
    ssh.machine_attendue = lambda h, p, adresses: h != LOCALE
    config = _ConfigFactice(host=PUBLIQUE)
    config.valeurs["alt_host"] = LOCALE
    reponses = {(LOCALE, 22): SONDE_SSH}
    controleur = _surveiller(monkeypatch, reponses, config, ssh)
    assert _sonder_en_direct(controleur) == ("retour", False, False, "")
    reponses[(PUBLIQUE, 22)] = SONDE_SSH
    assert _sonder_en_direct(controleur) == ("retour", True, False, "")


def test_sftp_sur_le_port_2222_n_est_pas_dropbear(monkeypatch):
    """Le SFTP du catalogue écoute aussi sur 2222 une fois le système démarré."""
    controleur = _surveiller(monkeypatch, {(PUBLIQUE, 2222): SONDE_SSH},
                             _ConfigFactice(host=PUBLIQUE))
    assert _sonder_en_direct(controleur) == ("retour", False, False, "")


def test_profil_sans_reglage_dropbear_essaie_le_port_habituel(monkeypatch):
    config = _ConfigFactice(dropbear=False, host=PUBLIQUE)
    config.valeurs["key_path"] = "cle"
    controleur = _surveiller(monkeypatch, {(PUBLIQUE, 2222): SONDE_DROPBEAR}, config)
    assert _sonder_en_direct(controleur) == ("retour", False, True, PUBLIQUE)


def test_une_sonde_qui_plante_n_arrete_pas_la_surveillance(monkeypatch):
    controleur = _surveiller(monkeypatch, {}, _ConfigFactice(host=PUBLIQUE))
    monkeypatch.setattr(rc, "_sonder_ensemble", lambda _c: 1 / 0)
    assert _sonder_en_direct(controleur) == ("retour", False, False, "")


# --------------------------------------------- clé vérifiée avant la saisie
def test_cle_refusee_annoncee_sans_demander_la_passphrase():
    controleur = _controleur()
    controleur._planifier_sonde = lambda _d: None
    messages, saisies = [], []
    controleur._emettre = lambda niveau, texte: messages.append((niveau, texte))
    controleur._demander_passphrase = lambda: saisies.append(1)
    controleur.reprendre_attente()
    controleur._on_acces_verifie(False, "Clé refusée.", dv.REFUS_CLE_PC)
    assert saisies == [] and not controleur.en_cours()
    assert messages[-1][0] == "probleme" and "Gérer les clés" in messages[-1][1]


def test_coupure_pendant_la_verification_relance_les_sondes():
    controleur = _controleur()
    sondes = []
    controleur._planifier_sonde = sondes.append
    controleur._emettre = lambda *_a: None
    controleur.reprendre_attente()
    controleur._on_acces_verifie(False, "Injoignable.", dv.REFUS_RESEAU)
    assert controleur.en_cours() and len(sondes) == 2


# ------------------------------------------- reconnexion après une coupure
class _Fenetre:
    """Juste ce que lit la séquence de reconnexion de `MainWindow`."""

    def __init__(self):
        self._essai_reconnexion_auto, self._echec_reseau = 0, True
        self.prevus = []

    def _planifier_reconnexion_auto(self, essai):
        self._essai_reconnexion_auto = essai
        self.prevus.append(essai)


def test_reconnexion_insiste_si_injoignable_mais_pas_sur_un_refus():
    from core.ssh import DELAIS_RECONNEXION_AUTO
    from ui.main_window import MainWindow

    suivre = MainWindow._suivre_reconnexion_auto
    f = _Fenetre()
    for _ in DELAIS_RECONNEXION_AUTO:        # Wi-Fi pas encore revenu
        suivre(f, "connexion")
        f._echec_reseau = True
        suivre(f, "erreur: injoignable")
    assert f.prevus == [1, 2, 3] and f._essai_reconnexion_auto is None

    f = _Fenetre()
    f._echec_reseau = False                  # clé ou mot de passe refusé
    suivre(f, "erreur: Authentification refusée")
    assert f.prevus == [] and f._essai_reconnexion_auto is None
    f = _Fenetre()
    suivre(f, "déconnecté")                  # déconnexion demandée à la main
    assert f.prevus == [] and f._essai_reconnexion_auto is None


# ------------------------------------- juste après le déverrouillage (26/12/2026)
def _apres_deverrouillage():
    controleur = _controleur()
    controleur.sondes, controleur.verifs = [], []
    controleur._planifier_sonde = controleur.sondes.append
    controleur._emettre = lambda *_a: None
    controleur._verifier_acces = lambda *_a: controleur.verifs.append(1)
    controleur.reprendre_attente()
    controleur._on_unlock_faite(True, "Disque déverrouillé.", True)
    return controleur


def test_dropbear_qui_s_arrete_ne_redemande_pas_la_passphrase():
    controleur = _apres_deverrouillage()
    avant = len(controleur.sondes)
    controleur._on_sonde_faite("retour", False, True, LOCALE)
    assert controleur.verifs == [] and controleur.en_cours()
    assert len(controleur.sondes) == avant + 1      # la surveillance continue


def test_dropbear_toujours_la_longtemps_apres_redemande():
    """Second disque chiffré : sa passphrase reste à donner."""
    controleur = _apres_deverrouillage()
    controleur._deverrouille_a -= rc._DELAI_APRES_DEVERROUILLAGE + 1
    controleur._on_sonde_faite("retour", False, True, LOCALE)
    assert controleur.verifs == [1]


def test_dropbear_disparu_pendant_la_saisie_n_abandonne_pas():
    controleur = _apres_deverrouillage()
    controleur._refus_deverrouillage = dv.REFUS_RESEAU
    controleur._on_unlock_faite(False, "Injoignable.", False)
    assert controleur.en_cours()
    controleur._refus_deverrouillage = dv.REFUS_CLE_PC
    controleur._on_unlock_faite(False, "Clé refusée.", False)
    assert not controleur.en_cours()
    assert controleur._deverrouille_a is None
