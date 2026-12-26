"""Tests de la brique 44 (redémarrer le serveur) — logique pure, sans Qt.

Couvre : parsing des détections LUKS/dropbear (+ les fixtures --fake
elles-mêmes, consommées ici plutôt que vérifiées à l'œil, cf. CLAUDE.md),
constructeurs de commandes (garde-fous « aucune commande interdite »), choix
du message d'avertissement de la carte, cible/configuration du déverrouillage
distant (`core.deverrouillage`), le magasin de clé d'hôte DISTINCT du TOFU
normal, la sonde de port (`core.ssh.sonde_port`), et le service factice.

Aucun widget Qt construit ici (convention du projet) : le contrôleur
d'orchestration (`ui/redemarrage_controleur.py`), qui pilote des QTimer et des
signaux, est exercé par `--fake --smoke` (construction de la carte, câblage
des signaux) plutôt que par des tests unitaires — comme le reste de l'UI.
"""
import inspect
import os
import re
import socket

import paramiko
import pytest

from core.config import Config
from core.deverrouillage import (
    _MAGASIN_PATH,
    CibleDeverrouillage,
    Deverrouillage,
    FakeDeverrouillage,
    _MagasinClesDeverrouillage,
    cible_depuis_config,
    deverrouillage_configure,
    make_deverrouillage,
    normaliser_dropbear_host,
)
from core.fichiers_proteges import FICHIERS_RACINE
from core.redemarrage import (
    CAS_CLAIR,
    CAS_PRET,
    CAS_SANS_DROPBEAR,
    avertissement,
    build_cryptroot_unlock_cmd,
    build_detect_dropbear_cmd,
    build_detect_luks_cmd,
    build_reboot_cmd,
    parse_dropbear_pret,
    parse_luks_racine,
)
from core.ssh import _KNOWN_HOSTS_PATH, sonde_port

_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def _fixture(nom: str) -> str:
    with open(os.path.join(_FIXTURES, nom), "r", encoding="utf-8") as fh:
        return fh.read()


# ============================================================================
#                          DÉTECTION — parse_luks_racine
# ============================================================================
def test_parse_luks_racine_marqueur_crypttab():
    assert parse_luks_racine("CRYPTTAB\ncrypt\n") is True


def test_parse_luks_racine_marqueur_crypt_seul():
    assert parse_luks_racine("disk\ncrypt\npart\n") is True


def test_parse_luks_racine_sortie_vide():
    assert parse_luks_racine("") is False


def test_parse_luks_racine_illisible_ne_leve_pas():
    assert parse_luks_racine("n'importe quoi\net encore autre chose 42") is False


def test_fixture_luks_est_bien_reconnue_chiffree():
    """La fixture --fake exerce le cas « LUKS » (voir core/fake_fixtures.py)."""
    assert parse_luks_racine(_fixture("redemarrage_detect_luks.txt")) is True


# ============================================================================
#                          DÉTECTION — parse_dropbear_pret
# ============================================================================
def test_parse_dropbear_pret_present():
    assert parse_dropbear_pret("PRET\n") is True


def test_parse_dropbear_pret_absent():
    assert parse_dropbear_pret("") is False
    assert parse_dropbear_pret("dropbear-initramfs installé mais pas prêt") is False


def test_fixture_dropbear_est_bien_reconnue_prete():
    assert parse_dropbear_pret(_fixture("redemarrage_detect_dropbear.txt")) is True


# ============================================================================
#                          CONSTRUCTEURS DE COMMANDES
# ============================================================================
def test_build_reboot_cmd():
    assert build_reboot_cmd() == "sudo reboot"


def test_build_cryptroot_unlock_cmd():
    cmd = build_cryptroot_unlock_cmd()
    assert "cryptroot-unlock" in cmd
    assert "sudo" not in cmd


def test_detection_luks_sans_sudo():
    """Jamais d'invite sur un rafraîchissement automatique (CLAUDE.md §Root)."""
    assert "sudo" not in build_detect_luks_cmd()


def test_detection_luks_ne_depend_plus_de_crypttab():
    """Révision du 27/09/2026 : un disque de sauvegarde ouvert au démarrage a sa
    ligne dans /etc/crypttab sans que la racine soit chiffrée — seule la chaîne
    des périphériques de « / » compte, parents compris (`lsblk -s` : une racine
    LVM sur LUKS doit donner `crypt`)."""
    from core.redemarrage import CONDITION_RACINE_CHIFFREE

    for cmd in (build_detect_luks_cmd(), CONDITION_RACINE_CHIFFREE):
        assert "crypttab" not in cmd
        assert "lsblk -snlo TYPE" in cmd
        assert "findmnt -nvo SOURCE /" in cmd
    assert CONDITION_RACINE_CHIFFREE.endswith("| grep -qx crypt")
    # Racine LVM sur LUKS, telle que `lsblk -s` la décrit (du bas vers le haut).
    assert parse_luks_racine("lvm\ncrypt\npart\ndisk\n") is True
    assert parse_luks_racine("part\ndisk\n") is False


def test_detection_dropbear_demande_root():
    """`/etc/dropbear/initramfs` est créé `install -d -m 700` par le dépôt de
    clé (`modules/installation.py::construire_depot_cle_dropbear`) : même un
    `test -s` d'un compte non-root échoue à la traversée du dossier —
    constaté sur le vrai serveur le 17/08/2026 (même symptôme que le port,
    voir `parcours/base_saine.py::_CHECK_DROPBEAR_PORT`). L'appelant
    (`modules/sante.py`) passe donc par `sudo_si_disponible`/`preparer_sudo`,
    jamais un dialogue surprise sur un rafraîchissement automatique."""
    cmd = build_detect_dropbear_cmd()
    assert cmd.startswith("sudo sh -c ")
    # Un seul `sudo`, en tête : `preparer_sudo`/`sudo_si_disponible` ne
    # réécrivent que celui-là.
    assert cmd.count("sudo ") == 1


@pytest.mark.parametrize(
    "cmd",
    [
        build_detect_luks_cmd(),
        build_detect_dropbear_cmd(),
        build_reboot_cmd(),
        build_cryptroot_unlock_cmd(),
    ],
)
def test_aucune_commande_interdite(cmd):
    for interdit in ("shutdown", "poweroff", "rm -r", "prune"):
        assert interdit not in cmd, f"{interdit!r} trouvé dans {cmd!r}"


# ============================================================================
#                    AVERTISSEMENT DE LA CARTE (tableau §4)
# ============================================================================
def test_avertissement_racine_non_chiffree():
    assert avertissement(False, False) == CAS_CLAIR
    # dropbear est indifférent si la racine n'est pas chiffrée.
    assert avertissement(False, True) == CAS_CLAIR


def test_avertissement_luks_et_dropbear_pret():
    assert avertissement(True, True) == CAS_PRET


def test_avertissement_luks_sans_dropbear():
    assert avertissement(True, False) == CAS_SANS_DROPBEAR


def test_avertissement_cas_inconnu_traite_comme_sans_dropbear():
    """Le 4e cas du tableau (« détection illisible ») n'a pas de branche dans
    `avertissement` : l'appelant (`modules/sante.py::_on_detect_luks`) le
    représente en passant luks=True — ce qui retombe ici sur le MÊME cas que
    « LUKS sans dropbear », jamais sur le message rassurant « reviendra seul ».
    """
    assert avertissement(True, False) == CAS_SANS_DROPBEAR


# ============================================================================
#              core.deverrouillage — cible de connexion (pur)
# ============================================================================
def test_cible_depuis_config_replie_sur_lhote_normal(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    cfg.set("host", "192.168.1.50")
    cible = cible_depuis_config(cfg)
    assert cible.host == "192.168.1.50"    # dropbear_host vide → repli sur host
    assert cible.port == 0
    assert cible.user == "root"
    assert cible.key_path == ""


def test_cible_depuis_config_dropbear_dedie(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    cfg.set("host", "192.168.1.50")
    cfg.set("dropbear_host", "192.168.1.51")
    cfg.set("dropbear_port", 2222)
    cfg.set("dropbear_key_path", "/chemin/vers/la/cle")
    cible = cible_depuis_config(cfg)
    assert cible.host == "192.168.1.51"    # dropbear_host renseigné → prioritaire
    assert cible.port == 2222
    assert cible.key_path == "/chemin/vers/la/cle"


def test_deverrouillage_configure_faux_par_defaut(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    assert deverrouillage_configure(cfg) is False


def test_deverrouillage_configure_vrai_avec_port_et_cle(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    cfg.set("dropbear_port", 2222)
    cfg.set("dropbear_key_path", "/chemin/vers/la/cle")
    assert deverrouillage_configure(cfg) is True


def test_deverrouillage_configure_faux_sans_cle(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    cfg.set("dropbear_port", 2222)   # port seul ne suffit pas : pas de clé
    assert deverrouillage_configure(cfg) is False


# ============================================================================
#     core.deverrouillage.normaliser_dropbear_host — saisie de l'écran Santé
# ============================================================================
def test_normaliser_dropbear_host_conserve_une_ip_differente():
    assert normaliser_dropbear_host(" 192.168.1.51 ", "192.168.1.50") == "192.168.1.51"


def test_normaliser_dropbear_host_efface_si_identique_a_lhote_normal():
    # Repli sur `cible_depuis_config` plutôt que dupliquer la même valeur.
    assert normaliser_dropbear_host("192.168.1.50", "192.168.1.50") == ""


def test_normaliser_dropbear_host_saisie_vide():
    assert normaliser_dropbear_host("", "192.168.1.50") == ""
    assert normaliser_dropbear_host("   ", "192.168.1.50") == ""


# ============================================================================
#           core.deverrouillage — magasin de clé d'hôte DISTINCT
# ============================================================================
def test_magasin_deverrouillage_distinct_du_known_hosts_normal():
    """Contrat ferme de la brique : jamais le même fichier que le TOFU normal."""
    assert _MAGASIN_PATH != _KNOWN_HOSTS_PATH
    assert os.path.basename(_MAGASIN_PATH) == "known_hosts_unlock.json"


def test_known_hosts_unlock_couvert_par_la_protection_locale():
    """Protégé (DPAPI) et exporté comme known_hosts.json (brique 18)."""
    assert "known_hosts_unlock.json" in FICHIERS_RACINE


class _FausseCle:
    """Simule paramiko.PKey : juste ce que `verify_or_add` regarde."""

    def __init__(self, nom: str, empreinte: str):
        self._nom = nom
        self._empreinte = empreinte

    def get_name(self) -> str:
        return self._nom

    def get_base64(self) -> str:
        return self._empreinte


def test_magasin_indexe_par_hote_et_port(tmp_path):
    magasin = _MagasinClesDeverrouillage(str(tmp_path / "known_hosts_unlock.json"))
    cle = _FausseCle("ssh-ed25519", "AAAA0000")

    magasin.verify_or_add("10.0.0.5", 2222, cle)
    magasin.verify_or_add("10.0.0.5", 2222, cle)  # même clé revalidée : ne lève pas

    # Même hôte, port DIFFÉRENT (ex. le SSH normal) : entrée séparée, pas de conflit.
    magasin.verify_or_add("10.0.0.5", 22, cle)

    autre = _FausseCle("ssh-ed25519", "BBBB1111")
    with pytest.raises(paramiko.SSHException):
        magasin.verify_or_add("10.0.0.5", 2222, autre)


def test_magasin_deverrouillage_naffecte_jamais_le_magasin_normal(tmp_path):
    """Écrire dans le magasin dédié ne touche jamais known_hosts.json (normal)."""
    chemin_normal = str(tmp_path / "known_hosts.json")
    chemin_deverrouillage = str(tmp_path / "known_hosts_unlock.json")
    magasin = _MagasinClesDeverrouillage(chemin_deverrouillage)
    magasin.verify_or_add("meme-hote.example", 2222, _FausseCle("ssh-ed25519", "AAAA"))
    assert not os.path.exists(chemin_normal)


# ============================================================================
#         core.deverrouillage — la passphrase ne fuite ni en commande ni au journal
# ============================================================================
def test_passphrase_jamais_en_argument_de_commande():
    """`build_cryptroot_unlock_cmd` ne prend aucun paramètre : la passphrase ne
    peut structurellement pas se retrouver dans une chaîne de commande."""
    assert list(inspect.signature(build_cryptroot_unlock_cmd).parameters) == []


def test_passphrase_jamais_reproduite_en_clair_au_journal():
    """Chaque INTERPOLATION `{...}` d'un appel `journal.*` qui mentionne
    `passphrase` doit être `len(passphrase)` — seule sa LONGUEUR est
    journalisée, jamais sa valeur (même discipline que `StreamHandle.send`,
    brique 23). Le mot « passphrase » en texte français ordinaire (hors
    interpolation, ex. « envoi de la passphrase impossible ») est légitime :
    seule une interpolation `{passphrase}` nue serait une fuite.
    """
    source = inspect.getsource(Deverrouillage._echanger)
    appels = re.findall(r"journal\.\w+\(([^\n]*)\)", source)
    assert appels  # le test ne prouve rien s'il ne trouve aucun appel
    verifie_au_moins_une_interpolation = False
    for appel in appels:
        for interpolation in re.findall(r"\{([^{}]*)\}", appel):
            if "passphrase" not in interpolation:
                continue
            verifie_au_moins_une_interpolation = True
            assert interpolation.strip() == "len(passphrase)", (
                f"la passphrase semble interpolée en clair : {appel!r}"
            )
    assert verifie_au_moins_une_interpolation  # sinon le test ne couvre rien


def test_deverrouiller_envoie_bien_sur_le_canal_sans_pty():
    """SANS pty, comme `cryptsetup --key-file=-` (brique 10) et `input_data`
    (brique 22) : un pty réafficherait la passphrase avant que le programme
    distant ne coupe l'écho lui-même."""
    source = inspect.getsource(Deverrouillage._echanger)
    assert "get_pty" not in source
    assert "sendall(payload)" in source
    assert "shutdown_write()" in source


# ============================================================================
#                    FakeDeverrouillage / fabrique
# ============================================================================
def test_deverrouiller_meme_signature_reel_et_fake():
    assert (list(inspect.signature(Deverrouillage.deverrouiller).parameters)
            == list(inspect.signature(FakeDeverrouillage.deverrouiller).parameters)
            == ["self", "passphrase"])


def test_fake_deverrouillage_succes_immediat_sans_reseau():
    cible = CibleDeverrouillage(host="x", port=2222, user="root", key_path="/tmp/cle")
    ok, message, connexion_etablie = FakeDeverrouillage(cible).deverrouiller("une-passphrase-de-test")
    assert ok is True
    assert message
    assert connexion_etablie is True


def test_deverrouiller_echec_avant_connexion_ne_dit_pas_connexion_etablie():
    """Port fermé (rien n'écoute) : `client.connect()` échoue AVANT même de
    parler à `cryptroot-unlock`. `connexion_etablie` doit rester False — c'est
    ce que `ui.redemarrage_controleur` regarde pour savoir s'il est utile de
    reproposer la passphrase (non : aucune saisie ne peut résoudre un échec de
    connexion). Reproduit en local, sans serveur réel : constaté par Yannis le
    19/08/2026 sur son serveur (« Authentication failed » en boucle), cause
    distincte reproduite ici via un port simplement fermé plutôt qu'une vraie
    authentification refusée — le point testé est la distinction des deux
    échecs, pas la cause précise du sien.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # port libéré tout de suite : personne n'écoute plus dessus

    cible = CibleDeverrouillage(host="127.0.0.1", port=port, user="root", key_path="")
    ok, message, connexion_etablie = Deverrouillage(cible).deverrouiller("peu importe")
    assert ok is False
    assert connexion_etablie is False
    assert message


def test_make_deverrouillage_fabrique_le_bon_type():
    cible = CibleDeverrouillage(host="x", port=2222, user="root", key_path="/tmp/cle")
    assert isinstance(make_deverrouillage(True, cible), FakeDeverrouillage)
    assert isinstance(make_deverrouillage(False, cible), Deverrouillage)


# ============================================================================
#                     core.ssh.sonde_port (brique 44)
# ============================================================================
def test_sonde_port_repond_quand_quelquun_ecoute():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        assert sonde_port("127.0.0.1", port, timeout=1.0) is True
    finally:
        s.close()


def test_sonde_port_ne_leve_pas_quand_rien_necoute():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # port libéré tout de suite : personne n'écoute plus dessus
    assert sonde_port("127.0.0.1", port, timeout=0.5) is False


# ============================================================================
#                  Config — nouvelles clés dropbear_* (par profil)
# ============================================================================
def test_config_defauts_dropbear(tmp_path):
    cfg = Config(str(tmp_path / "config.json"))
    assert cfg.get("dropbear_port") == 0
    assert cfg.get("dropbear_host") == ""
    assert cfg.get("dropbear_user") == "root"
    assert cfg.get("dropbear_key_path") == ""


# ============================================================================
#     CONTRÔLE CROISÉ — la clé de CE PC est-elle autorisée côté serveur ?
# ============================================================================
from core.cles_ssh import parser_authorized_keys  # noqa: E402
from core.redemarrage import CAS_CLE_ABSENTE, cle_locale_autorisee  # noqa: E402


def _empreinte_fixture() -> str:
    """Empreinte de la clé déposée dans la fixture (calculée, pas recopiée)."""
    sortie = _fixture("redemarrage_detect_dropbear.txt")
    lignes = [l for l in sortie.splitlines() if l.startswith("ssh-")]
    return parser_authorized_keys("\n".join(lignes))[0].empreinte


def test_detection_dropbear_lit_les_cles_et_garde_le_code_zero():
    """Le contenu des clés suit « PRET », et un emplacement absent (cas normal :
    un seul des deux existe) ne doit pas faire échouer la détection."""
    cmd = build_detect_dropbear_cmd()
    assert "echo PRET && " in cmd
    assert "cat /etc/dropbear/initramfs/authorized_keys" in cmd
    assert "|| true" in cmd


def test_parse_dropbear_pret_exige_une_ligne_entiere():
    """Un commentaire de clé contenant « PRET » ne suffit pas."""
    assert parse_dropbear_pret("ssh-ed25519 AAAA PRET@pc\n") is False
    assert parse_dropbear_pret("PRET\nssh-ed25519 AAAA moi@pc\n") is True


def test_cle_locale_autorisee_presente():
    sortie = _fixture("redemarrage_detect_dropbear.txt")
    empreinte = _empreinte_fixture()
    assert empreinte.startswith("SHA256:")
    assert cle_locale_autorisee(sortie, empreinte) is True


def test_cle_locale_autorisee_autre_pc():
    """Plusieurs PC, un serveur : la clé déposée est celle d'un autre poste."""
    sortie = _fixture("redemarrage_detect_dropbear.txt")
    assert cle_locale_autorisee(sortie, "SHA256:uneAutreCleQuiNestPasLa") is False


def test_cle_locale_autorisee_sans_cle_locale_ou_sans_pret():
    sortie = _fixture("redemarrage_detect_dropbear.txt")
    assert cle_locale_autorisee(sortie, "") is False          # clé du PC illisible
    sans_pret = sortie.replace("PRET\n", "")
    assert cle_locale_autorisee(sans_pret, _empreinte_fixture()) is False


def test_avertissement_cle_de_ce_pc_absente():
    assert avertissement(True, True, cle_pc=False) == CAS_CLE_ABSENTE
    assert avertissement(True, True, cle_pc=True) == CAS_PRET
    # Sans dropbear côté serveur, c'est bien « à mettre en place », pas « clé absente ».
    assert avertissement(True, False, cle_pc=False) == CAS_SANS_DROPBEAR
    assert avertissement(False, True, cle_pc=False) == CAS_CLAIR


def test_textes_de_la_carte_couvrent_tous_les_cas():
    """Chaque cas a son texte et sa confirmation (sinon KeyError à l'affichage)."""
    import modules.sante as sante

    from core.redemarrage import CAS_NON_VERIFIE

    for cas in (CAS_CLAIR, CAS_PRET, CAS_SANS_DROPBEAR, CAS_CLE_ABSENTE, CAS_NON_VERIFIE):
        assert cas in sante._REDEM_TEXTES
        assert cas in sante._REDEM_CONFIRMATIONS


# ============================================================================
#     PLUSIEURS PC — retrouver la clé autorisée parmi celles de ce PC
# ============================================================================
from core.redemarrage import chemin_cle_autorisee, parse_dropbear_port  # noqa: E402


def test_detection_dropbear_lit_le_port():
    cmd = build_detect_dropbear_cmd()
    assert "dropbear.conf" in cmd
    assert parse_dropbear_port("PRET\nPORT 2222\nssh-ed25519 AAAA moi@pc\n") == 2222
    assert parse_dropbear_port("PRET\n") == 0
    assert parse_dropbear_port(_fixture("redemarrage_detect_dropbear.txt")) == 2222


def test_chemin_cle_autorisee_retrouve_la_cle_parmi_celles_du_pc():
    """2e PC : dropbear_key_path vide, mais la clé du profil est autorisée."""
    sortie = _fixture("redemarrage_detect_dropbear.txt")
    locales = {"SHA256:autre": "C:/cles/autre", _empreinte_fixture(): "C:/cles/id_gestionnaire"}
    assert chemin_cle_autorisee(sortie, locales) == "C:/cles/id_gestionnaire"
    assert chemin_cle_autorisee(sortie, {"SHA256:autre": "C:/cles/autre"}) == ""
    assert chemin_cle_autorisee(sortie, {}) == ""


def test_la_ligne_port_nest_pas_prise_pour_une_cle():
    sortie = _fixture("redemarrage_detect_dropbear.txt")
    assert "PORT " in sortie
    assert cle_locale_autorisee(sortie, _empreinte_fixture()) is True


def test_cle_avec_options_et_fin_de_ligne_windows():
    """Options devant la clé (`no-port-forwarding,…`) et CRLF : même empreinte."""
    cle = [l for l in _fixture("redemarrage_detect_dropbear.txt").splitlines()
           if l.startswith("ssh-")][0]
    sortie = f"PRET\r\nPORT 2222\r\nno-port-forwarding,no-agent-forwarding {cle}\r\n"
    assert cle_locale_autorisee(sortie, _empreinte_fixture()) is True


# ============================================================================
#     DÉTECTION NON LANCÉE (pas de sudo) — « je ne sais pas » ≠ « non »
# ============================================================================
def test_avertissement_detection_non_verifiee():
    """Sans mot de passe sudo, la détection dropbear ne tourne pas : la carte
    ne doit pas affirmer « pas configuré » (constaté le 29/10/2026)."""
    from core.redemarrage import CAS_NON_VERIFIE

    assert avertissement(True, None) == CAS_NON_VERIFIE
    assert avertissement(True, None, cle_pc=True) == CAS_NON_VERIFIE
    # Racine en clair : rien à vérifier, le serveur reviendra seul.
    assert avertissement(False, None) == CAS_CLAIR


# ============================================================================
#     CLÉS DE CE PC RANGÉES HORS PROFIL (dossier `cles/`, `~/.ssh`)
# ============================================================================
def test_cles_privees_des_dossiers(tmp_path):
    from core.cles_ssh import cles_privees_des_dossiers

    (tmp_path / "id_a").write_text("privée")
    (tmp_path / "id_a.pub").write_text("ssh-ed25519 AAAA a")
    (tmp_path / "orpheline").write_text("privée sans .pub")
    (tmp_path / "seule.pub").write_text("ssh-ed25519 AAAA b")
    (tmp_path / "sous_dossier").mkdir()
    absent = str(tmp_path / "absent")

    assert cles_privees_des_dossiers([str(tmp_path), absent]) == [str(tmp_path / "id_a")]


def test_cle_hors_profil_retrouvee(tmp_path):
    """Une paire générée dans `cles/` et autorisée côté dropbear est reconnue
    comme celle de ce PC, même si le profil cite une autre clé."""
    from core.cles_ssh import cles_privees_des_dossiers, empreintes_locales

    ligne = _fixture("redemarrage_detect_dropbear.txt").splitlines()[-1].strip()
    (tmp_path / "id_dropbear").write_text("privée")
    (tmp_path / "id_dropbear.pub").write_text(ligne + "\n")
    sortie = "PRET\nPORT 2222\n" + ligne + "\n"
    chemins = ["", str(tmp_path / "inexistante")] + cles_privees_des_dossiers([str(tmp_path)])
    assert chemin_cle_autorisee(sortie, empreintes_locales(chemins)) == str(tmp_path / "id_dropbear")


# ============================================================================
#     POINT DE `dpkg-query -f=.` COLLÉ AU MARQUEUR (vrai serveur, 29/10/2026)
# ============================================================================
def test_detection_dropbear_point_de_dpkg_colle():
    """Le vrai serveur rendait « .PRET » : la carte disait « pas configuré »."""
    ligne = _fixture("redemarrage_detect_dropbear.txt").splitlines()[-1].strip()
    sortie = ".PRET\nPORT 2222\n" + ligne + "\n"
    assert parse_dropbear_pret(sortie) is True
    assert parse_dropbear_port(sortie) == 2222
    assert len(chemin_cle_autorisee(sortie, {_empreinte_de(ligne): "cle"})) > 0


def test_detection_dropbear_point_de_dpkg_ecarte():
    """La commande n'envoie plus la sortie de dpkg-query sur stdout."""
    assert "dropbear-initramfs >/dev/null 2>&1 &&" in build_detect_dropbear_cmd()


def _empreinte_de(ligne: str) -> str:
    from core.cles_ssh import parser_authorized_keys
    return parser_authorized_keys(ligne)[0].empreinte


# ============================================================================
#     VÉRIFICATION AVANT REDÉMARRAGE (24/12/2026)
# ============================================================================
def test_avertissement_fichier_de_cle_absent_du_pc():
    """Clé autorisée côté serveur, mais la clé privée a disparu du PC."""
    from core.redemarrage import CAS_FICHIER_CLE_ABSENT

    assert avertissement(True, True, cle_pc=True, fichier_cle=False) == CAS_FICHIER_CLE_ABSENT
    assert avertissement(True, True, cle_pc=True, fichier_cle=True) == CAS_PRET
    # Clé non autorisée : le message « clé absente » prime.
    assert avertissement(True, True, cle_pc=False, fichier_cle=False) == CAS_CLE_ABSENTE
    # Disque non chiffré : rien à déverrouiller, le fichier n'importe pas.
    assert avertissement(False, True, cle_pc=True, fichier_cle=False) == CAS_CLAIR


def test_texte_du_cas_fichier_de_cle_absent():
    import modules.sante as sante
    from core.redemarrage import CAS_FICHIER_CLE_ABSENT

    assert CAS_FICHIER_CLE_ABSENT in sante._REDEM_TEXTES
    assert CAS_FICHIER_CLE_ABSENT in sante._REDEM_CONFIRMATIONS


def test_cle_hote_connue_lit_le_magasin(tmp_path):
    from core import deverrouillage as dv

    magasin = dv._MagasinClesDeverrouillage(str(tmp_path / "kh_unlock.json"))
    assert not dv.cle_hote_connue(["serveur"], 2222, magasin)
    dv.epingler_cles_hote(["serveur"], 2222, [("ssh-ed25519", "AAAAC3NzaC1lZDI1NTE5AAAAIabc")], magasin)
    assert dv.cle_hote_connue(["autre", "serveur"], 2222, magasin)
    # Autre port, port nul ou aucun hôte : inconnue.
    assert not dv.cle_hote_connue(["serveur"], 22, magasin)
    assert not dv.cle_hote_connue(["serveur"], 0, magasin)
    assert not dv.cle_hote_connue([], 2222, magasin)


def test_le_clic_redemarrer_relit_le_deverrouillage_avant_de_confirmer():
    """Le clic relance la détection (avec sudo) AVANT la confirmation : la
    confirmation ne repose plus sur un état périmé ou « pas vérifié »."""
    import modules.sante as sante

    page = next(c for c in vars(sante).values()
                if isinstance(c, type) and hasattr(c, "_on_reboot_click"))
    clic = inspect.getsource(page._on_reboot_click)
    assert "build_detect_dropbear_cmd" in clic
    assert "build_detect_luks_cmd" in clic
    assert "confirm_action" not in clic
    assert "confirm_action" in inspect.getsource(page._confirmer_redemarrage)
