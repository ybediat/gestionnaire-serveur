"""Page Stockage (Disques, Docker, FTP / SFTP) — logique pure, sans widgets."""

from collections import deque
from types import SimpleNamespace

from modules.stockage import CMD_BINDS, CMD_PS, CMD_VOLUMES, ONGLETS, onglet_canonique
from modules.stockage_docker import SectionDocker, conteneurs_du_volume


def test_onglets_dans_l_ordre_voulu():
    assert [nom for nom, _titre in ONGLETS] == ["disques", "docker", "ftp"]
    assert [titre for _nom, titre in ONGLETS] == ["Disques", "Docker", "FTP / SFTP"]


def test_onglet_canonique_lecture_normalisee_et_alias():
    assert onglet_canonique("Disques") == "disques"
    assert onglet_canonique("  FTP / SFTP ") == "ftp"
    assert onglet_canonique("ftp / sftp") == "ftp"   # espaces insécables
    assert onglet_canonique("fichiers") == "ftp"                # ancienne page
    assert onglet_canonique("Volumes") == "docker"
    assert onglet_canonique("disque") == "disques"
    assert onglet_canonique("") is None
    assert onglet_canonique(None) is None
    assert onglet_canonique("inconnu") is None


def test_inspection_binds_reussit_aussi_sans_conteneur():
    assert "if [ -n \"$ids\" ]; then" in CMD_BINDS
    assert CMD_BINDS.endswith("; fi")


def test_lectures_ont_une_reponse_factice():
    """Mode fake : chaque lecture de la page a sa réponse (règle du projet)."""
    from core.ssh import FakeSshService

    ssh = FakeSshService()
    for cmd in (CMD_PS, CMD_VOLUMES, CMD_BINDS):
        resultat = ssh.run(cmd)
        assert resultat.exit_code == 0, cmd
        assert resultat.stdout.strip(), cmd


def test_conteneurs_du_volume_correspondance_exacte():
    conteneurs = [
        SimpleNamespace(name="nextcloud", mounts="nextcloud_data, config"),
        SimpleNamespace(name="autre", mounts="data2"),
        SimpleNamespace(name="vide", mounts=""),
    ]
    assert conteneurs_du_volume("nextcloud_data", conteneurs) == ["nextcloud"]
    assert conteneurs_du_volume(" config ", conteneurs) == ["nextcloud"]
    # « data » n'appartient pas à « data2 ».
    assert conteneurs_du_volume("data", conteneurs) == []
    assert conteneurs_du_volume("", conteneurs) == []
    assert conteneurs_du_volume("x", None) == []


def test_operations_volume_executees_sequentiellement_avec_une_seule_relecture():
    appels = []
    callbacks = []
    terminees = []
    relectures = []
    section = SimpleNamespace(
        _volume_operation_running=False,
        _volume_operations=deque(),
        _volume_refresh_needed=False,
        _session_generation=0,
        _ssh=SimpleNamespace(
            run_async=lambda cmd, callback: (
                appels.append(cmd), callbacks.append(callback)
            )
        ),
        _demander_relecture=lambda: relectures.append(True),
    )
    section._run_next_volume_operation = lambda: (
        SectionDocker._run_next_volume_operation(section)
    )

    SectionDocker._enqueue_volume_operation(
        section, "docker system df -v", lambda _r: terminees.append("tailles")
    )
    SectionDocker._enqueue_volume_operation(
        section,
        "docker volume prune -f",
        lambda _r: terminees.append("prune"),
        refresh_needed=True,
    )
    assert appels == ["docker system df -v"]

    callbacks.pop(0)(SimpleNamespace(exit_code=0, stderr=""))
    assert appels == ["docker system df -v", "docker volume prune -f"]
    assert terminees == ["tailles"]
    assert not relectures

    callbacks.pop(0)(SimpleNamespace(exit_code=0, stderr=""))
    assert terminees == ["tailles", "prune"]
    assert relectures == [True]


def test_operation_d_une_ancienne_connexion_ignoree():
    callbacks = []
    terminees = []
    section = SimpleNamespace(
        _volume_operation_running=False,
        _volume_operations=deque(),
        _volume_refresh_needed=False,
        _session_generation=0,
        _ssh=SimpleNamespace(run_async=lambda cmd, callback: callbacks.append(callback)),
        _demander_relecture=lambda: None,
    )
    section._run_next_volume_operation = lambda: (
        SectionDocker._run_next_volume_operation(section)
    )
    SectionDocker._enqueue_volume_operation(
        section, "docker volume rm x", lambda _r: terminees.append("rm"), refresh_needed=True
    )
    section._session_generation = 1   # changement de serveur entre-temps
    callbacks.pop()(SimpleNamespace(exit_code=0, stderr=""))
    assert terminees == []


def test_anciens_identifiants_redirigent_vers_la_page_stockage():
    from ui.main_window import MODULE_IDS, MainWindow, _PAGES_SANS_CONNEXION

    assert "stockage" in MODULE_IDS and "fichiers" not in MODULE_IDS
    assert MainWindow._ALIAS_PAGES["fichiers"] == ("stockage", "ftp")
    assert MainWindow._ALIAS_PAGES["sante"] == ("stockage", "disques")
    # L'onglet FTP marche sans le serveur : pas de voile global sur la page.
    assert "stockage" in _PAGES_SANS_CONNEXION
