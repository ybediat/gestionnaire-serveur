"""Vérification des bibliothèques graphiques Linux avant le démarrage de Qt."""
from core import bibliotheques_linux as bl


def _disponible_sauf(*absentes):
    return lambda nom: nom not in absentes


def test_tout_present_rien_a_signaler():
    assert bl.bibliotheques_manquantes({"DISPLAY": ":0"}, _disponible_sauf()) == []


def test_x11_sans_libxcb_cursor():
    manquantes = bl.bibliotheques_manquantes(
        {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}, _disponible_sauf("libxcb-cursor.so.0"))
    assert manquantes == ["libxcb-cursor.so.0"]


def test_wayland_complet_dispense_de_xcb():
    # Qt ouvre sa fenêtre en Wayland : les paquets xcb ne sont pas exigés.
    manquantes = bl.bibliotheques_manquantes(
        {"XDG_SESSION_TYPE": "Wayland ", "WAYLAND_DISPLAY": "wayland-0"},
        _disponible_sauf("libxcb-cursor.so.0", "libxcb-icccm.so.4"))
    assert manquantes == []


def test_wayland_incomplet_cite_xcb():
    manquantes = bl.bibliotheques_manquantes(
        {"XDG_SESSION_TYPE": "wayland"},
        _disponible_sauf("libwayland-cursor.so.0", "libxcb-icccm.so.4"))
    assert manquantes == ["libxcb-icccm.so.4"]


def test_egl_toujours_exige_meme_offscreen():
    manquantes = bl.bibliotheques_manquantes(
        {"QT_QPA_PLATFORM": "offscreen"}, _disponible_sauf("libEGL.so.1", "libxcb-icccm.so.4"))
    assert manquantes == ["libEGL.so.1"]


def test_qt_qpa_platform_liste_et_options():
    assert bl.plateformes_candidates({"QT_QPA_PLATFORM": "Wayland:option;xcb"}) == ["wayland", "xcb"]
    assert bl.plateformes_candidates({}) == ["xcb"]


def test_famille_distribution():
    assert bl.famille_distribution('NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n') == "apt"
    assert bl.famille_distribution('ID=linuxmint\nID_LIKE="ubuntu debian"') == "apt"
    assert bl.famille_distribution('ID="fedora"') == "dnf"
    assert bl.famille_distribution("ID=manjaro\nID_LIKE=arch") == "pacman"
    assert bl.famille_distribution("ID=gentoo") is None


def test_commande_installation_sans_doublon():
    commande = bl.commande_installation(
        ["libxcb-randr.so.0", "libxcb-shape.so.0", "libxcb-cursor.so.0"], "dnf")
    assert commande == "sudo dnf install libxcb xcb-util-cursor"
    assert bl.commande_installation(["libEGL.so.1"], None) is None


def test_message_donne_la_commande():
    texte = bl.message_manquantes(["libxcb-cursor.so.0", "libxcb-icccm.so.4"], "apt")
    assert "sudo apt install libxcb-cursor0 libxcb-icccm4" in texte
    assert "libxcb-cursor.so.0" in texte


def test_toutes_les_listes_ont_un_paquet_par_famille():
    for nom in bl.COMMUNES + bl.XCB + bl.WAYLAND:
        assert set(bl.PAQUETS[nom]) == set(bl.COMMANDES), nom


def test_alerte_sans_bureau_ecrit_seulement_sur_stderr(capsys, monkeypatch):
    appels = []
    monkeypatch.setattr(bl.subprocess, "run", lambda *a, **k: appels.append(a))
    bl.afficher_alerte("bonjour", env={})
    assert "bonjour" in capsys.readouterr().err
    assert appels == []


def test_opensuse_reconnu():
    assert bl.famille_distribution('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"') == "zypper"
    assert bl.commande_installation(["libxcb-cursor.so.0"], "zypper") == \
        "sudo zypper install libxcb-cursor0"


def test_bibliotheques_xcb_secondaires_verifiees():
    manquantes = bl.bibliotheques_manquantes(
        {"DISPLAY": ":0"}, _disponible_sauf("libxcb-xfixes.so.0"))
    assert manquantes == ["libxcb-xfixes.so.0"]
    assert "libxcb-xfixes0" in bl.message_manquantes(manquantes, "apt")


def test_bibliotheque_embarquee_dans_le_dossier_de_l_application(tmp_path, monkeypatch):
    # ctypes refuse le nom seul (absent du système) mais accepte le chemin complet
    # du fichier posé à côté de l'exécutable : la bibliothèque n'est pas manquante.
    (tmp_path / "libexemple.so.1").write_bytes(b"")
    charges = []

    def faux_cdll(nom):
        charges.append(nom)
        if "/" not in nom:
            raise OSError("introuvable")

    monkeypatch.setattr(bl.ctypes, "CDLL", faux_cdll)
    assert bl.bibliotheque_disponible("libexemple.so.1", [str(tmp_path)])
    assert charges[-1] == str(tmp_path / "libexemple.so.1")
    assert not bl.bibliotheque_disponible("libautre.so.1", [str(tmp_path)])


def test_alerte_impose_une_locale_utf8(monkeypatch):
    # En locale C/POSIX, zenity refuse le texte accentué : la locale UTF-8 est imposée.
    envs = []
    monkeypatch.setattr(bl.shutil, "which", lambda nom: "/usr/bin/" + nom)
    monkeypatch.setattr(bl.subprocess, "run", lambda *a, **k: envs.append(k["env"]))
    bl.afficher_alerte("é", env={"DISPLAY": ":0", "LANG": ""})
    assert envs[-1]["LC_ALL"] == "C.UTF-8"
    bl.afficher_alerte("é", env={"DISPLAY": ":0", "LANG": "fr_FR.UTF-8"})
    assert "LC_ALL" not in envs[-1]
