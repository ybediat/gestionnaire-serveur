"""Fonctions pures du prototype Applications V1."""
import base64
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QSize, Signal
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

import modules.applications_v1 as applications_v1
from core.docker_api import parse_docker_ps
from core.services_perso import BoutonDef, RoutineDef, ServiceDef, enregistrer
from core.ssh import CommandResult, FakeSshService
from modules.applications_v1 import (
    ApplicationsV1Page,
    CMD_DOCKER_MOUNTS,
    CMD_DOCKER_PS,
    CMD_DOCKER_STATS,
    commande_analyse_stockage,
    commande_action,
    commande_existence_stockage,
    commande_liste_stockage,
    commande_point_montage_volume,
    commande_preparation_telechargement,
    commande_suppression_stockage,
    chemin_temporaire_telechargement,
    CMD_MONTAGES_EN_MARCHE,
    conteneurs_utilisant,
    motif_suppression_refusee,
    conteneur_nextcloud,
    conteneur_postgres,
    conteneurs_attendus,
    est_nextcloud,
    est_postgres,
    etat_application,
    parse_analyse_stockage,
    parse_liste_stockage,
    parse_type_racine_stockage,
    regrouper_applications,
)
from ui.helpers import DynamicStackedWidget


class _WidgetAvecTaille(QWidget):
    def __init__(self, normale, minimale):
        super().__init__()
        self._normale = QSize(*normale)
        self._minimale = QSize(*minimale)

    def sizeHint(self):
        return self._normale

    def minimumSizeHint(self):
        return self._minimale


def test_pile_outils_suit_uniquement_la_taille_de_la_page_visible(qapp):
    petite = _WidgetAvecTaille((240, 120), (160, 80))
    grande = _WidgetAvecTaille((900, 700), (600, 500))
    pile = DynamicStackedWidget()
    pile.addWidget(petite)
    pile.addWidget(grande)

    pile.setCurrentWidget(petite)
    assert pile.sizeHint() == QSize(240, 120)
    assert pile.minimumSizeHint() == QSize(160, 80)

    pile.setCurrentWidget(grande)
    assert pile.sizeHint() == QSize(900, 700)
    assert pile.minimumSizeHint() == QSize(600, 500)


def _conteneurs(texte):
    return parse_docker_ps(texte)


def test_regroupe_une_stack_compose_en_une_application():
    sortie = (
        '{"Names":"cloud-app","Image":"nextcloud:31","State":"running",'
        '"Status":"Up 1 hour","Labels":"com.docker.compose.project=cloud"}\n'
        '{"Names":"cloud-db","Image":"mariadb:11","State":"running",'
        '"Status":"Up 1 hour","Labels":"com.docker.compose.project=cloud"}'
    )
    applications = regrouper_applications(_conteneurs(sortie))
    assert len(applications) == 1
    assert applications[0].nom == "Cloud"
    assert {c.name for c in applications[0].conteneurs} == {"cloud-app", "cloud-db"}


def test_conteneur_autonome_reprend_le_nom_du_service_declare():
    sortie = '{"Names":"outil-1","Image":"outil:1","State":"exited"}'
    service = SimpleNamespace(conteneur="outil-1", nom="Mon outil")
    application = regrouper_applications(_conteneurs(sortie), [service])[0]
    assert application.nom == "Mon outil"
    assert application.services_declares == (service,)


def test_etat_degrade_prioritaire_sur_running():
    sortie = (
        '{"Names":"app","State":"running",'
        '"Status":"Up 2 minutes (unhealthy)","Labels":""}'
    )
    application = regrouper_applications(_conteneurs(sortie))[0]
    assert etat_application(application) == ("dégradée", "danger")


def test_etat_partiel_dune_stack():
    sortie = (
        '{"Names":"a","State":"running","Labels":"com.docker.compose.project=x"}\n'
        '{"Names":"b","State":"exited","Labels":"com.docker.compose.project=x"}'
    )
    texte, niveau = etat_application(regrouper_applications(_conteneurs(sortie))[0])
    assert niveau == "warning" and "1/2" in texte


def test_nextcloud_est_reconnu_par_stack_image_ou_nom_configure():
    par_stack = regrouper_applications(
        _conteneurs(
            '{"Names":"cloud-app","Image":"autre:1","State":"running",'
            '"Labels":"com.docker.compose.project=nextcloud"}'
        )
    )[0]
    par_image = regrouper_applications(
        _conteneurs('{"Names":"cloud","Image":"nextcloud:31","State":"running"}')
    )[0]
    assert est_nextcloud(par_stack)
    assert est_nextcloud(par_image)
    assert est_nextcloud(par_image, "cloud")
    assert conteneur_nextcloud(par_stack) == "cloud-app"
    assert conteneur_nextcloud(par_image) == "cloud"


def test_postgres_est_reconnu_par_image_ou_nom_configure():
    application = regrouper_applications(
        _conteneurs(
            '{"Names":"metier","Image":"outil:1","State":"running",'
            '"Labels":"com.docker.compose.project=metier"}\n'
            '{"Names":"metier-db","Image":"postgres:17-alpine","State":"running",'
            '"Labels":"com.docker.compose.project=metier"}'
        )
    )[0]
    configure = regrouper_applications(
        _conteneurs(
            '{"Names":"base-interne","Image":"image-privee:1","State":"running"}'
        )
    )[0]

    assert est_postgres(application)
    assert conteneur_postgres(application) == "metier-db"
    assert est_postgres(configure, "base-interne")
    assert conteneur_postgres(configure, "base-interne") == "base-interne"


def test_commande_action_quote_les_noms_et_refuse_les_entrees_invalides():
    assert commande_action("restart", ["app", "nom bizarre"]) == "docker restart app 'nom bizarre'"
    with pytest.raises(ValueError):
        commande_action("rm", ["app"])
    with pytest.raises(ValueError):
        commande_action("start", [])


def test_commandes_stockage_protegent_les_chemins_et_refusent_un_chemin_relatif():
    analyse = commande_analyse_stockage("/srv/données avec espace")
    liste = commande_liste_stockage("/srv/données avec espace")
    assert analyse.startswith("sudo sh -c ") and "du -sh" in analyse and "df -hP" in analyse
    assert liste.startswith("sudo sh -c ") and "-maxdepth 1" in liste
    assert "[ -d " in liste and "[ -f " in liste and "-maxdepth 0" in liste
    assert commande_point_montage_volume("volume avec espace").endswith("'volume avec espace'")
    with pytest.raises(ValueError):
        commande_analyse_stockage("volume-relatif")
    with pytest.raises(ValueError):
        commande_liste_stockage("volume-relatif")


def test_preparation_telechargement_est_securisee_et_valide_son_temporaire():
    commande = commande_preparation_telechargement("/srv/données/fichier avec espace.bin")
    assert commande.startswith("sudo sh -c ")
    assert "mktemp /tmp/gestionnaire-stockage.XXXXXX" in commande
    assert "chmod 600" in commande
    assert chemin_temporaire_telechargement(
        "/tmp/gestionnaire-stockage.A1b2c3\n"
    ) == "/tmp/gestionnaire-stockage.A1b2c3"
    assert chemin_temporaire_telechargement("/etc/passwd") == ""
    archive = commande_preparation_telechargement(
        "/srv/données/mes documents", est_dossier=True
    )
    assert "tar -czf" in archive
    assert "-C " in archive and "mes documents" in archive
    with pytest.raises(ValueError):
        commande_preparation_telechargement("fichier-relatif")
    with pytest.raises(ValueError):
        commande_preparation_telechargement("/", est_dossier=True)


def test_commande_suppression_stockage_distingue_dossier_et_volume():
    commande = commande_suppression_stockage("/opt/stacks/outil/mes data")
    assert commande.startswith("sudo sh -c ")
    assert "/opt/stacks/outil/mes data" in commande
    assert "realpath -e" in commande and 'rm -rf -- "$r"' in commande
    assert commande_suppression_stockage(
        "/var/lib/docker/volumes/outil-data/_data", "volume", "outil-data"
    ) == "docker volume rm -- outil-data"
    for refuse in ("/", "/srv", "/srv/apps/outil data", "/opt/stacks",
                   "/opt/stacks/outil", "/opt/stacks/../etc/x", "chemin/relatif"):
        with pytest.raises(ValueError):
            commande_suppression_stockage(refuse)


def test_commande_suppression_fichier_non_recursive_et_gardee():
    from modules.applications_v1 import commande_suppression_fichier

    commande = commande_suppression_fichier("/opt/stacks/app/compose.yaml.bak-20260101-120000")
    assert commande.startswith("sudo sh -c ")
    assert "rm -f --" in commande and "rm -rf" not in commande
    assert "realpath -e" in commande and '"$z"/*/*' in commande
    assert '[ -f "$r" ]' in commande
    for refuse in ("/etc/passwd", "/opt/stacks/app", "/opt/stacks/../etc/x", "relatif"):
        with pytest.raises(ValueError):
            commande_suppression_fichier(refuse)


def test_envoi_fichier_commande_et_validations():
    from modules.applications_v1 import (
        commande_envoi_fichier,
        commande_nettoyage_envoi,
        dossier_temporaire_envoi,
        fichier_temporaire_envoi,
        nom_fichier_envoi_valide,
    )

    dossier = "/tmp/gestionnaire-envoi.AbC123"
    source = fichier_temporaire_envoi(dossier)
    commande = commande_envoi_fichier(source, "/opt/stacks/app/.env")
    assert commande.startswith("sudo sh -c ")
    assert "rm -rf" not in commande
    assert "realpath -e" in commande and '"$z"/*/*' in commande
    assert "mv -f --" in commande and ".bak-" in commande and "ROTATION" in commande
    assert "chmod 644" in commande and "--reference" in commande
    for refuse in ("/etc/passwd", "/opt/stacks/app", "/opt/stacks/../etc/x", "relatif"):
        with pytest.raises(ValueError):
            commande_envoi_fichier(source, refuse)
    with pytest.raises(ValueError):
        commande_envoi_fichier("/etc/shadow", "/opt/stacks/app/.env")
    assert dossier_temporaire_envoi(dossier + "\n") == dossier
    for faux in ("", "/tmp/autre.X", "/var/gestionnaire-envoi.X", "/tmp/gestionnaire-envoi."):
        assert dossier_temporaire_envoi(faux) == ""
    assert "rmdir" in commande_nettoyage_envoi(dossier) and "rm -r " not in commande_nettoyage_envoi(dossier)
    with pytest.raises(ValueError):
        commande_nettoyage_envoi("/home/yannis")
    for mauvais in ("", ".", "..", "a/b", "a\nb"):
        assert nom_fichier_envoi_valide(mauvais)
    assert nom_fichier_envoi_valide("compose.yaml") == ""


def test_envoi_dossier_commande_et_validations():
    from modules.applications_v1 import commande_envoi_dossier, fichier_temporaire_envoi

    source = fichier_temporaire_envoi("/tmp/gestionnaire-envoi.AbC123")
    commande = commande_envoi_dossier(source, "/opt/stacks/app/site", 2048)
    assert commande.startswith("sudo sh -c ")
    # Jamais de suppression récursive, jamais de fusion avec un existant.
    assert "rm -r" not in commande and "rm -f" not in commande
    assert "realpath -e" in commande and '"$z"/*/*' in commande
    assert "existe déjà" in commande and "mv -T --" in commande
    assert "--no-same-owner" in commande and "chmod 644" in commande
    assert "k=1026" in commande  # 2 Ko arrondis + 1 Mo de marge
    for refuse in ("/etc/site", "/opt/stacks/app", "/opt/stacks/../etc/x", "relatif"):
        with pytest.raises(ValueError):
            commande_envoi_dossier(source, refuse)
    with pytest.raises(ValueError):
        commande_envoi_dossier("/etc/shadow", "/opt/stacks/app/site")


def test_inventaire_et_archive_dossier_local(tmp_path):
    import tarfile
    import threading
    import unicodedata

    from modules.applications_v1 import (
        EnvoiAnnule,
        construire_archive_envoi,
        inventaire_dossier_local,
    )

    # Nom décomposé (NFD, comme sur macOS) : il doit ressortir composé (NFC).
    racine = tmp_path / unicodedata.normalize("NFD", "Créa")
    (racine / "sous" / "vide").mkdir(parents=True)
    (racine / "a.txt").write_text("abc", encoding="utf-8")
    (racine / "sous" / "b.bin").write_bytes(b"\x00" * 10)

    inv = inventaire_dossier_local(str(racine))
    assert inv.erreur == "" and inv.nom == "Créa"
    assert (inv.fichiers, inv.dossiers, inv.taille) == (2, 3, 13)
    archive = tmp_path / "envoi.tar.gz"
    construire_archive_envoi(inv.entrees, str(archive))
    with tarfile.open(archive) as tar:
        membres = {m.name: m for m in tar.getmembers()}
    assert set(membres) == {"Créa", "Créa/a.txt", "Créa/sous", "Créa/sous/b.bin", "Créa/sous/vide"}
    assert membres["Créa/a.txt"].mode == 0o644 and membres["Créa/sous"].mode == 0o755
    assert all(m.uid == 0 and (m.isfile() or m.isdir()) for m in membres.values())

    assert inventaire_dossier_local(str(tmp_path / "absent")).erreur

    annulation = threading.Event()
    annulation.set()
    with pytest.raises(EnvoiAnnule):
        construire_archive_envoi(inv.entrees, str(tmp_path / "x.tar.gz"), annulation)
    with pytest.raises(EnvoiAnnule):
        inventaire_dossier_local(str(racine), annulation)


def test_envoi_dossier_place_et_delai(tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace as NS

    from modules.applications_v1 import (
        InventaireDossier,
        commande_place_envoi_dossier,
        delai_installation_dossier,
        motif_place_locale_insuffisante,
        taille_max_archive,
    )

    # Pas de plafond fixe : seule la place compte. Le majorant couvre l'archive.
    inv = InventaireDossier(entrees=[], fichiers=3, dossiers=1, taille=10 * 1024 * 1024)
    assert taille_max_archive(inv) >= inv.taille + 4 * 512
    monkeypatch.setattr(shutil, "disk_usage", lambda _c: NS(free=100))
    assert "Pas assez de place sur ce PC" in motif_place_locale_insuffisante(1000, str(tmp_path))
    assert motif_place_locale_insuffisante(50, str(tmp_path)) == ""
    commande = commande_place_envoi_dossier("/opt/stacks/app", 2048, 4096)
    assert commande.startswith("sudo sh -c ") and "stat -c %d" in commande
    assert "ka=3" in commande and "kd=1028" in commande
    with pytest.raises(ValueError):
        commande_place_envoi_dossier("relatif", 1, 1)
    assert delai_installation_dossier(0) == 600
    assert delai_installation_dossier(5 * 1024 ** 3) == 600 + 1024


@pytest.mark.skipif(
    not __import__("shutil").which("sh") or __import__("os").name == "nt",
    reason="script serveur rejoué seulement sous un shell POSIX",
)
def test_envoi_dossier_script_rejoue(tmp_path, tmp_hors_systeme):
    """Rejoue le script serveur (sans sudo) dans une fausse zone de stacks."""
    import os
    import shlex
    import subprocess
    import tempfile

    from modules.applications_v1 import (
        commande_envoi_dossier,
        commande_place_envoi_dossier,
        construire_archive_envoi,
        fichier_temporaire_envoi,
        inventaire_dossier_local,
    )

    local = tmp_path / "pc" / "site"
    (local / "css").mkdir(parents=True)
    (local / "index.html").write_text("<p>ok</p>", encoding="utf-8")
    (local / "css" / "s.css").write_text("p{}", encoding="utf-8")
    zone = tmp_path / "stacks"
    (zone / "app").mkdir(parents=True)
    depot = tempfile.mkdtemp(prefix="gestionnaire-envoi.", dir="/tmp")
    try:
        source = fichier_temporaire_envoi(depot)
        inv = inventaire_dossier_local(str(local))
        construire_archive_envoi(inv.entrees, source)
        cible = str(zone / "app" / "site")

        def lancer():
            commande = commande_envoi_dossier(source, cible, inv.taille, str(zone))
            script = shlex.split(commande)[3]  # « sudo sh -c <script> »
            return subprocess.run(["sh", "-c", script], capture_output=True, text=True)

        place = shlex.split(commande_place_envoi_dossier(str(zone / "app"), 10, inv.taille))[3]
        assert subprocess.run(["sh", "-c", place], capture_output=True).returncode == 0
        enorme = shlex.split(commande_place_envoi_dossier(str(zone / "app"), 10, 1024 ** 5))[3]
        refus = subprocess.run(["sh", "-c", enorme], capture_output=True, text=True)
        assert refus.returncode == 3 and "Pas assez de place" in refus.stderr

        resultat = lancer()
        assert resultat.returncode == 0, resultat.stderr
        assert (zone / "app" / "site" / "css" / "s.css").read_text() == "p{}"
        assert oct(os.stat(zone / "app" / "site" / "index.html").st_mode & 0o777) == "0o644"
        assert not [n for n in os.listdir(zone / "app") if n.startswith(".gs-envoi")]
        # Deuxième envoi : la cible existe, refus sans rien toucher.
        resultat = lancer()
        assert resultat.returncode == 3 and "existe déjà" in resultat.stderr
    finally:
        for nom in os.listdir(depot):
            os.remove(os.path.join(depot, nom))
        os.rmdir(depot)


def test_suppression_limitee_a_l_interieur_du_dossier_d_une_stack():
    """Règle du 28/09/2026 : geste accompagné, mais seulement DANS une stack."""
    for chemin in ("/etc/localtime", "/var/run/docker.sock", "/home/yannis",
                   "/var/lib/docker", "/usr/local", "/opt/stacks",
                   "/opt/stacksbis/app/data", "/opt/stacks/../etc/passwd"):
        assert "À L'INTÉRIEUR" in motif_suppression_refusee(chemin), chemin
    assert "dossier de la stack elle-même" in motif_suppression_refusee(
        "/opt/stacks/nextcloud"
    )
    assert motif_suppression_refusee("/opt/stacks/nextcloud/data") == ""
    assert motif_suppression_refusee("/opt/stacks/nextcloud/data/sous/dossier/") == ""
    # Le dossier des stacks vient du profil…
    assert motif_suppression_refusee(
        "/srv/stacks/app/data", stacks_dir="/srv/stacks"
    ) == ""
    assert motif_suppression_refusee("/opt/stacks/app/data", stacks_dir="/srv/stacks")
    # … mais un réglage dangereux désactive tout plutôt que d'élargir la zone.
    for dangereux in ("/", "/home", "/etc", "relatif"):
        assert "Réglages" in motif_suppression_refusee(
            "/home/yannis/app/data", stacks_dir=dangereux
        )
    # Un volume Docker n'est pas concerné : Docker se protège lui-même.
    assert motif_suppression_refusee("/var/lib/docker/volumes/x/_data", "volume") == ""


def test_la_garde_serveur_est_rejouee_dans_la_commande():
    commande = commande_suppression_stockage("/opt/stacks/app/data")
    # lien symbolique, zone, conteneurs en marche (parent ou sous-dossier)
    assert '[ "$r" != "$t" ]' in commande
    assert '"$z"/*/*' in commande
    assert "docker ps -q --no-trunc" in commande
    assert 'case "$s/" in "$r"/*' in commande
    assert 'case "$r/" in "$s"/*' in commande


def test_conteneurs_utilisant_un_stockage():
    from core.docker_api import MountInfo

    montages = [
        MountInfo("web", "bind", "/opt/stacks/app/data", "/data"),
        MountInfo("pg", "bind", "/opt/stacks/app/data/pg", "/var/lib/postgresql"),
        MountInfo("backup", "bind", "/opt/stacks/app", "/stack"),
        MountInfo("autre", "bind", "/opt/stacks/app/database", "/db"),
        MountInfo("vol", "volume", "app-data", "/v"),
    ]
    assert conteneurs_utilisant(montages, "/opt/stacks/app/data") == [
        "backup", "pg", "web"
    ]
    assert conteneurs_utilisant(montages, "/x", "volume", "app-data") == ["vol"]
    assert conteneurs_utilisant(montages, "/x", "volume", "autre") == []


def test_commande_existence_stockage_distingue_dossier_et_volume():
    assert commande_existence_stockage("/srv/apps/outil data") == (
        "sudo test -e '/srv/apps/outil data'"
    )
    assert commande_existence_stockage(
        "/var/lib/docker/volumes/outil-data/_data", "volume", "outil-data"
    ) == "docker volume inspect outil-data"


def test_parse_analyse_et_liste_stockage():
    analyse = parse_analyse_stockage(
        "12M\t/srv/data\n\n__DF__\n"
        "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
        "/dev/sda 100G 60G 40G 60% /srv\n"
    )
    assert analyse == ("12M", "100G", "40G", "60%")
    from datetime import datetime

    # Six champs par élément : genre, octets, horodatage, propriétaire, droits, nom.
    instant_fichier = datetime(2026, 9, 9, 10, 0).timestamp()
    instant_dossier = datetime(2026, 9, 8, 9, 0).timestamp()
    liste = "\0".join([
        "R", "0", "", "", "", "d",
        "f", "2048", f"{instant_fichier:.4f}", "yannis", "644", "notes.txt",
        "d", "4096", str(instant_dossier), "root", "755", "documents",
        "P", "1000000", "250000", "", "", "", "",
    ])
    sortie_liste = base64.b64encode(liste.encode()).decode()
    assert parse_type_racine_stockage(sortie_liste) == "d"
    # Dates au format JJ/MM/AAAA, à l'heure de ce PC.
    assert parse_liste_stockage(sortie_liste) == [
        ("d", 4096, "08/09/2026 09:00", "documents"),
        ("f", 2048, "09/09/2026 10:00", "notes.txt"),
    ]
    elements = applications_v1.parse_elements_stockage(sortie_liste, "/srv/data")
    assert elements[1].chemin == "/srv/data/notes.txt"
    assert elements[1].proprietaire == "yannis" and elements[1].droits == "rw-r--r--"
    assert applications_v1.parse_place_stockage(sortie_liste) == (
        "244,1 Mo libres sur 976,6 Mo"
    )


def test_commandes_stockage_ont_des_reponses_en_mode_simulation():
    commandes = (
        commande_point_montage_volume("outil-data"),
        commande_analyse_stockage("/var/lib/docker/volumes/outil-data/_data"),
        commande_liste_stockage("/var/lib/docker/volumes/outil-data/_data"),
    )
    for commande in commandes:
        trouve, corps, code = FakeSshService._match(commande)
        assert trouve and code == 0 and corps, commande
    assert parse_analyse_stockage(FakeSshService._match(commandes[1])[1]) is not None
    assert parse_liste_stockage(FakeSshService._match(commandes[2])[1])


class _SshV2(QObject):
    state_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.tunnels = set()
        self.flux = []
        self.commandes = []
        self.est_root = True

    @property
    def supporte_interactif(self):
        return True

    def is_connected(self):
        return True

    def run_async(self, commande, callback, **_ignore):
        self.commandes.append(commande)
        sorties = {
            CMD_DOCKER_PS: (
                '{"Names":"outil","Image":"exemple:2","State":"running",'
                '"Status":"Up 3 hours (healthy)","Ports":"0.0.0.0:8080->80/tcp",'
                '"Mounts":"outil-data","Labels":"com.docker.compose.project=outil,'
                'com.docker.compose.service=web"}'
            ),
            CMD_DOCKER_STATS: (
                '{"Name":"outil","CPUPerc":"1.5%","MemUsage":"42MiB / 1GiB",'
                '"MemPerc":"4.2%"}'
            ),
            CMD_DOCKER_MOUNTS: (
                '/outil|[{"Type":"volume","Name":"outil-data","Source":"outil-data",'
                '"Destination":"/data","RW":true}]'
            ),
        }
        if commande in sorties:
            sortie = sorties[commande]
        elif commande.startswith("docker volume inspect"):
            sortie = "/var/lib/docker/volumes/outil-data/_data\n"
        elif "du -sh --" in commande:
            sortie = (
                "12M\t/var/lib/docker/volumes/outil-data/_data\n\n__DF__\n"
                "Filesystem Size Used Avail Use% Mounted on\n"
                "/dev/sda 100G 60G 40G 60% /var/lib/docker\n"
            )
        elif "find " in commande and "-maxdepth 1" in commande:
            brut = "\0".join([
                "R", "0", "", "", "", "d",
                "d", "4096", "1788940800", "root", "755", "documents",
                "f", "2048", "1788944400", "root", "644", "note.txt", "",
            ])
            sortie = base64.b64encode(brut.encode()).decode()
        else:
            sortie = ""
        callback(CommandResult(0, sortie, "", 0.01))

    def is_tunnel_active(self, nom):
        return nom in self.tunnels

    def start_tunnel(self, nom, _port):
        self.tunnels.add(nom)
        return 18080

    def stop_tunnel(self, nom):
        self.tunnels.discard(nom)

    def stream(self, commande, input_data=None, interactif=False):
        assert input_data is None
        handle = _HandleV2(interactif)
        self.flux.append((commande, interactif, handle))
        return handle


class _HandleV2(QObject):
    line_received = Signal(str)
    invite_recue = Signal(str)
    finished = Signal(int)

    def __init__(self, interactif):
        super().__init__()
        self.interactif = interactif
        self.reponses = []
        self.stoppe = False

    def send(self, texte):
        self.reponses.append(texte)
        return True

    def send_ctrl_c(self):
        self.reponses.append("\x03")
        return True

    def stop(self):
        self.stoppe = True


class _ConfigV2(dict):
    def __init__(self, path):
        super().__init__(backup_dir="/srv/backups")
        self.path = str(path)


def _page_v2(tmp_path, qapp, avec_commande=False):
    config = _ConfigV2(tmp_path / "config.json")
    if avec_commande:
        enregistrer(
            str(tmp_path / "services.json"),
            [
                ServiceDef(
                    id="outil",
                    nom="Mon outil",
                    conteneur="outil",
                    boutons=[BoutonDef("Vérifier", "docker exec {conteneur} test -f /data/ok")],
                    routines=[
                        RoutineDef(
                            "Entretien",
                            ["echo première", "echo ignorée"],
                            "echo finale",
                        )
                    ],
                )
            ],
        )
    ouverts = []
    services = SimpleNamespace(
        ssh=_SshV2(),
        config=config,
        page_exists=lambda page_id: page_id == "logs",
        open_page=lambda *args, **kwargs: ouverts.append((args, kwargs)),
    )
    page = ApplicationsV1Page(services)
    page.refresh()
    qapp.processEvents()
    return page, ouverts


def test_v2_affiche_infos_stockage_et_lien_si_aucune_commande(tmp_path, qapp):
    page, _ouverts = _page_v2(tmp_path, qapp)
    assert page._liste.count() == 1
    # Nom, Statut, Depuis, CPU, Mémoire, Réseau, bouton « ⋯ ».
    assert page._conteneurs.columnCount() == 7
    assert page._conteneurs.topLevelItem(0).text(3) == "1,5 %"
    assert page._stockage_tree.topLevelItemCount() == 1
    textes = [b.text() for b in page.findChildren(QPushButton)]
    assert "Ouvrir l'interface web" in textes
    # Gestes moins fréquents rangés dans le menu « Plus ».
    assert page._stop_tunnel_btn.text() == "Arrêter la redirection"
    assert "Configurer dans Mes services…" in textes
    assert not any(lab.text() == "Applications" for lab in page.findChildren(QLabel))
    page.deleteLater()


def test_v2_renvoie_vers_l_onglet_postgres_pour_une_application_postgres(
    tmp_path, qapp
):
    page, _ouverts = _page_v2(tmp_path, qapp)
    page._applications = regrouper_applications(
        _conteneurs(
            '{"Names":"outil-db","Image":"postgres:17-alpine","State":"running",'
            '"Labels":"com.docker.compose.project=outil"}'
        )
    )
    page._remplir_liste()

    # Plus de page Postgres embarquée : une carte renvoie vers l'onglet.
    assert not hasattr(page, "_postgres_page")
    assert page._carte_postgres.isVisibleTo(page)
    assert "outil-db" in page._postgres_info.text()
    assert page._outils_stack.currentWidget() is page._commandes
    page._postgres_btn.click()
    assert _ouverts[-1] == (("apps",), {"onglet": "postgres", "conteneur": "outil-db"})

    # Une application sans Postgres ne montre pas la carte.
    page._applications = regrouper_applications(
        _conteneurs('{"Names":"web","Image":"nginx:1","State":"running"}')
    )
    page._remplir_liste()
    assert not page._carte_postgres.isVisibleTo(page)
    page.deleteLater()


def test_v2_analyse_copie_et_explore_un_volume_nomme(tmp_path, qapp):
    page, _ouverts = _page_v2(tmp_path, qapp)
    boutons = {bouton.text(): bouton for bouton in page.findChildren(QPushButton)}

    boutons["Copier le chemin"].click()
    chemin = "/var/lib/docker/volumes/outil-data/_data"
    assert QApplication.clipboard().text() == chemin

    boutons["Analyser"].click()
    assert "Données : 12M" in page._stockage_details.text()
    assert "Libre : 40G" in page._stockage_details.text()

    boutons["Voir le contenu"].click()
    explorateur = page._explorateur_stockage
    assert explorateur is not None
    assert explorateur.windowTitle() == "Contenu du stockage"
    assert explorateur._arbre.topLevelItemCount() == 2
    assert explorateur._arbre.topLevelItem(0).text(0) == "documents"
    assert boutons["Voir le contenu"].toolTip() == (
        "Naviguer dans un stockage ou le supprimer"
    )
    assert all(
        "rm " not in commande and "delete" not in commande
        for commande in page._ssh.commandes
    )
    explorateur.close()
    page.deleteLater()


def test_v2_supprime_le_stockage_depuis_son_explorateur(
    tmp_path, qapp, monkeypatch
):
    monkeypatch.setattr(applications_v1, "confirm_action", lambda *_a, **_k: True)
    monkeypatch.setattr(
        applications_v1.QInputDialog,
        "getText",
        lambda *_a, **_k: ("Oui", True),
    )
    page, _ouverts = _page_v2(tmp_path, qapp)
    page._voir_stockage_btn.click()
    explorateur = page._explorateur_stockage
    assert explorateur._supprimer_btn.isEnabled()

    explorateur._supprimer_btn.click()

    assert page._ssh.commandes[-1] == "docker volume rm -- outil-data"
    stockage = page._stockage_tree.topLevelItem(0)
    assert "montage reste déclaré" in page._stockage_details.text()
    assert stockage.text(0).endswith("(supprimé)")
    # Accès affiché en pastille ; le texte reste dans l'info-bulle.
    assert "en attente de recréation" in stockage.toolTip(4)

    page.refresh()

    stockage = page._stockage_tree.topLevelItem(0)
    assert not stockage.text(0).endswith("(supprimé)")
    page.deleteLater()


def test_explorateur_supprime_un_dossier_hote(tmp_path, qapp, monkeypatch):
    monkeypatch.setattr(applications_v1, "confirm_action", lambda *_a, **_k: True)
    monkeypatch.setattr(
        applications_v1.QInputDialog,
        "getText",
        lambda *_a, **_k: ("Oui", True),
    )
    ssh = _SshV2()
    explorateur = applications_v1.ExplorateurStockage(
        ssh, "/opt/stacks/outil/mes data", type_stockage="bind"
    )
    assert not explorateur._motif_label.isVisibleTo(explorateur)
    explorateur._supprimer_btn.click()

    # D'abord la vérification des conteneurs en marche, puis la suppression.
    assert ssh.commandes[-2] == CMD_MONTAGES_EN_MARCHE
    assert ssh.commandes[-1] == commande_suppression_stockage(
        "/opt/stacks/outil/mes data"
    )
    explorateur.deleteLater()


def test_explorateur_explique_pourquoi_il_ne_supprime_pas_hors_stack(qapp):
    ssh = _SshV2()
    explorateur = applications_v1.ExplorateurStockage(
        ssh, "/srv/apps/outil data", type_stockage="bind"
    )
    assert not explorateur._supprimer_btn.isEnabled()
    assert explorateur._motif_label.isVisibleTo(explorateur)
    assert "À L'INTÉRIEUR" in explorateur._motif_label.text()
    explorateur._supprimer_stockage()
    assert all("rm " not in commande for commande in ssh.commandes)
    explorateur.deleteLater()


def test_explorateur_demande_d_arreter_l_application_avant_de_supprimer(
    qapp, monkeypatch
):
    class SshOccupe(_SshV2):
        def run_async(self, commande, callback, **kwargs):
            if commande == CMD_MONTAGES_EN_MARCHE:
                self.commandes.append(commande)
                callback(CommandResult(
                    0,
                    '/outil-web|[{"Type":"bind","Source":"/opt/stacks/outil",'
                    '"Destination":"/app","RW":true}]\n',
                    "", 0.01,
                ))
                return
            super().run_async(commande, callback, **kwargs)

    messages = []
    monkeypatch.setattr(
        applications_v1.QMessageBox, "exec",
        lambda boite: messages.append(boite.informativeText()),
    )
    confirmations = []
    monkeypatch.setattr(
        applications_v1, "confirm_action",
        lambda *_a, **_k: confirmations.append(True) or True,
    )
    ssh = SshOccupe()
    explorateur = applications_v1.ExplorateurStockage(
        ssh, "/opt/stacks/outil/data", type_stockage="bind"
    )
    explorateur._supprimer_btn.click()

    assert messages and "outil-web" in messages[0]
    assert "« Arrêter »" in messages[0]
    assert confirmations == []
    assert all("rm -rf" not in commande for commande in ssh.commandes)
    # Rien n'est verrouillé : l'utilisateur peut réessayer après l'arrêt.
    assert explorateur._supprimer_btn.isEnabled()
    assert explorateur._arbre.isEnabled()
    explorateur.deleteLater()


def test_explorateur_ferme_ignore_les_reponses_en_vol(qapp, monkeypatch):
    confirmations = []
    monkeypatch.setattr(
        applications_v1, "confirm_action",
        lambda *_a, **_k: confirmations.append(True) or True,
    )

    class SshDiffere(_SshV2):
        def __init__(self):
            super().__init__()
            self.en_attente = []

        def run_async(self, commande, callback, **kwargs):
            if commande == CMD_MONTAGES_EN_MARCHE:
                self.en_attente.append(callback)
                return
            super().run_async(commande, callback, **kwargs)

    ssh = SshDiffere()
    explorateur = applications_v1.ExplorateurStockage(
        ssh, "/opt/stacks/outil/data", type_stockage="bind"
    )
    explorateur._supprimer_btn.click()
    explorateur.close()
    ssh.en_attente[0](CommandResult(0, "", "", 0.01))
    assert confirmations == []
    assert all("rm -rf" not in commande for commande in ssh.commandes)
    explorateur.deleteLater()


def test_explorateur_edite_et_cree_un_fichier_dans_le_stockage(
    tmp_path, qapp, monkeypatch
):
    appels = []
    monkeypatch.setattr(
        "ui.editeur_fichier.ouvrir_editeur",
        lambda *args, **kwargs: appels.append((args, kwargs)),
    )
    page, _ouverts = _page_v2(tmp_path, qapp)
    page._voir_stockage_btn.click()
    explorateur = page._explorateur_stockage
    fichier = explorateur._arbre.topLevelItem(1)
    explorateur._arbre.setCurrentItem(fichier)
    assert explorateur._act_editer.isEnabled()

    explorateur._act_editer.trigger()

    assert appels[-1][1]["chemin"].endswith("/note.txt")
    assert appels[-1][1]["racine_autorisee"].endswith("/outil-data/_data")

    monkeypatch.setattr(
        applications_v1.QInputDialog,
        "getText",
        lambda *_a, **_k: ("nouveau.conf", True),
    )
    explorateur._act_nouveau_fichier.trigger()
    assert appels[-1][1]["chemin"].endswith("/nouveau.conf")
    page.deleteLater()


def test_explorateur_telecharge_le_fichier_selectionne(tmp_path, qapp, monkeypatch):
    class SshTelechargement(_SshV2):
        def __init__(self):
            super().__init__()
            self.transferts = []

        def run_async(self, commande, callback, **kwargs):
            if "mktemp /tmp/gestionnaire-stockage.XXXXXX" in commande:
                self.commandes.append(commande)
                callback(CommandResult(
                    0, "/tmp/gestionnaire-stockage.A1b2c3\n", "", 0.01
                ))
                return
            super().run_async(commande, callback, **kwargs)

        def sftp_get(self, distant, local, avance, termine):
            self.transferts.append((distant, local))
            avance(7, 7)
            termine(True, "")
            return SimpleNamespace(cancel=lambda: None)

    destination = tmp_path / "note.txt"
    monkeypatch.setattr(
        applications_v1.QFileDialog,
        "getSaveFileName",
        lambda _parent, _titre, nom, **_k: (str(tmp_path / nom), ""),
    )
    ssh = SshTelechargement()
    explorateur = applications_v1.ExplorateurStockage(
        ssh, "/var/lib/docker/volumes/outil-data/_data"
    )
    fichier = explorateur._arbre.topLevelItem(1)
    explorateur._arbre.setCurrentItem(fichier)

    assert explorateur._act_telecharger.isEnabled()
    explorateur._act_telecharger.trigger()

    assert ssh.transferts == [
        ("/tmp/gestionnaire-stockage.A1b2c3", str(destination))
    ]
    assert ssh.commandes[-1] == "rm -f -- /tmp/gestionnaire-stockage.A1b2c3"
    assert "téléchargé" in explorateur._info.text()
    assert explorateur._act_telecharger.isEnabled()

    dossier = explorateur._arbre.topLevelItem(0)
    explorateur._arbre.setCurrentItem(dossier)
    assert explorateur._act_telecharger.text() == "Télécharger le dossier…"
    explorateur._act_telecharger.trigger()

    assert ssh.transferts[-1] == (
        "/tmp/gestionnaire-stockage.A1b2c3",
        str(tmp_path / "documents.tar.gz"),
    )
    assert any("tar -czf" in commande for commande in ssh.commandes)
    explorateur.deleteLater()


def test_explorateur_ne_prend_pas_un_fichier_monte_pour_un_dossier(
    qapp, monkeypatch
):
    class SshFichier(_SshV2):
        def run_async(self, commande, callback, **_ignore):
            self.commandes.append(commande)
            brut = "\0".join([
                "R", "0", "", "", "", "f",
                "f", "128", "1789207200", "root", "644", "config.yml", "",
            ])
            callback(CommandResult(0, base64.b64encode(brut.encode()).decode(), "", 0.01))

    chemins = []
    explorateur = applications_v1.ExplorateurStockage(
        SshFichier(), "/srv/apps/outil/config.yml"
    )
    monkeypatch.setattr(
        explorateur, "_ouvrir_editeur_texte", lambda chemin: chemins.append(chemin)
    )
    fichier = explorateur._arbre.topLevelItem(0)
    explorateur._arbre.setCurrentItem(fichier)

    assert explorateur._arbre.topLevelItemCount() == 1
    assert "est un fichier" in explorateur._info.text()
    assert not explorateur._act_nouveau_fichier.isEnabled()
    assert explorateur._act_editer.isEnabled()

    explorateur._act_editer.trigger()
    assert chemins == ["/srv/apps/outil/config.yml"]
    explorateur.deleteLater()


def test_editeur_ouvert_depuis_un_stockage_refuse_den_sortir(qapp, monkeypatch):
    import ui.editeur_fichier as editeur_fichier

    erreurs = []
    monkeypatch.setattr(
        editeur_fichier,
        "show_error",
        lambda _parent, titre, message: erreurs.append((titre, message)),
    )
    ssh = _SshV2()
    dialogue = editeur_fichier.EditeurFichier(
        None,
        ssh,
        chemin="/etc/hosts",
        racine_autorisee="/srv/apps/outil",
    )

    assert ssh.commandes == []
    assert erreurs and "rester dans le stockage" in erreurs[-1][1]
    dialogue.deleteLater()


def test_v2_execute_la_commande_sur_place_dans_une_console_interactive(
    tmp_path, qapp, monkeypatch
):
    monkeypatch.setattr(applications_v1, "confirm_action", lambda *_a, **_k: True)
    page, ouverts = _page_v2(tmp_path, qapp, avec_commande=True)
    page.show()
    qapp.processEvents()
    verifier = next(b for b in page.findChildren(QPushButton) if b.text() == "Vérifier")
    verifier.setFocus()
    verifier.click()

    assert ouverts == []
    commande, interactif, handle = page._ssh.flux[-1]
    assert commande == "docker exec outil test -f /data/ok"
    assert interactif is True
    assert not page._commandes_console._reply_edit.hasFocus()

    handle.line_received.emit("fichier présent")
    handle.invite_recue.emit("Continuer ? [o/N]")
    qapp.processEvents()
    assert page._commandes_console._reply_edit.hasFocus()
    page._commandes_console._reply_edit.setText("o")
    page._commandes_console._send_btn.click()
    assert handle.reponses == ["o"]

    handle.finished.emit(0)
    sortie = page._commandes_console._console._view.toPlainText()
    assert "fichier présent" in sortie
    assert "code 0" in sortie
    assert page._commande_en_cours is False
    page.deleteLater()


def test_v2_routine_ignore_la_suite_apres_echec_mais_execute_la_finale(
    tmp_path, qapp, monkeypatch
):
    monkeypatch.setattr(applications_v1, "confirm_action", lambda *_a, **_k: True)
    page, _ouverts = _page_v2(tmp_path, qapp, avec_commande=True)
    routine = next(b for b in page.findChildren(QPushButton) if b.text() == "↻ Entretien")
    routine.click()

    commande, _interactif, premiere = page._ssh.flux[-1]
    assert commande == "echo première"
    premiere.finished.emit(1)

    commande, _interactif, finale = page._ssh.flux[-1]
    assert commande == "echo finale"
    assert all(cmd != "echo ignorée" for cmd, _i, _h in page._ssh.flux)
    finale.finished.emit(0)
    sortie = page._commandes_console._console._view.toPlainText()
    assert "ignorée : echo ignorée" in sortie
    assert "== Échec ==" in sortie
    page.deleteLater()


def test_v2_remplace_les_commandes_par_nextcloud_et_sait_le_selectionner(tmp_path, qapp):
    page, _ouverts = _page_v2(tmp_path, qapp)
    nextcloud = regrouper_applications(
        _conteneurs(
            '{"Names":"cloud-app","Image":"nextcloud:31","State":"running",'
            '"Labels":"com.docker.compose.project=cloud"}'
        )
    )[0]
    page._applications = [page._applications[0], nextcloud]
    page._remplir_liste()
    page.set_params(application_id="stack:nextcloud")
    assert page._application_selectionnee() == nextcloud
    assert page._outils_stack.currentWidget() is page._nextcloud_page
    assert page._nextcloud_page._conteneur == "cloud-app"
    page._nextcloud_page.refresh_status()
    assert any(
        "docker exec -u www-data cloud-app php occ" in cmd
        for cmd in page._ssh.commandes
    )
    page._nextcloud_page._begin_op()
    page._nextcloud_page.set_container("autre-cloud")
    commande_etape = page._nextcloud_page._occ_cmd(
        ["maintenance:mode", "--off"],
        page._nextcloud_page._conteneur_operation,
    )
    assert " cloud-app " in commande_etape
    page._nextcloud_page._end_op()
    page.deleteLater()


def test_v2_commande_sudo_passe_le_mot_de_passe_par_l_entree_standard(
    tmp_path, qapp, monkeypatch
):
    """Même traitement que « Mes services » : pas d'invite sudo dans la console."""
    monkeypatch.setattr(applications_v1, "confirm_action", lambda *_a, **_k: True)
    amorces = []
    monkeypatch.setattr(
        applications_v1, "amorcer_sudo",
        lambda _p, commandes, _ssh=None: amorces.append(list(commandes)) or True,
    )
    monkeypatch.setattr(
        applications_v1, "preparer_sudo",
        lambda _p, cmd, _ssh=None: (
            (cmd.replace("sudo ", "sudo -S -p '' ", 1), "mdp\n")
            if cmd.startswith("sudo ") else (cmd, None)
        ),
    )

    class SshSudo(_SshV2):
        def stream(self, commande, input_data=None, interactif=False):
            assert not (input_data is not None and interactif)
            handle = _HandleV2(interactif)
            self.flux.append((commande, interactif, handle))
            self.entrees = getattr(self, "entrees", []) + [input_data]
            return handle

    monkeypatch.setitem(globals(), "_SshV2", SshSudo)
    page, _ouverts = _page_v2(tmp_path, qapp, avec_commande=True)
    assert isinstance(page._ssh, SshSudo)
    service = page._application_selectionnee().services_declares[0]
    page._executer_bouton(service, BoutonDef("Relancer", "sudo systemctl restart outil"))

    assert amorces == [["sudo systemctl restart outil"]]
    commande, interactif, handle = page._ssh.flux[-1]
    assert commande == "sudo -S -p '' systemctl restart outil"
    assert interactif is False and page._ssh.entrees[-1] == "mdp\n"
    # Flux sans pty : la zone de réponse reste grisée, même sur une invite.
    handle.invite_recue.emit("Password:")
    assert not page._commandes_console._reply_edit.isEnabled()
    handle.finished.emit(0)
    assert page._commande_en_cours is False

    # Une commande sans sudo reste interactive, comme avant.
    page._executer_bouton(service, service.boutons[0])
    assert page._ssh.flux[-1][1] is True and page._ssh.entrees[-1] is None
    page._ssh.flux[-1][2].finished.emit(0)
    page.deleteLater()


def test_v2_backup_dir_suit_la_destination_des_sauvegardes(tmp_path, qapp):
    """Un bouton doit écrire au même endroit que depuis « Mes services »."""
    page, _ouverts = _page_v2(tmp_path, qapp)
    service = ServiceDef(id="s", nom="S", conteneur="outil")
    assert page._contexte_commande(service)["backup_dir"] == "/srv/backups"

    page._config.update(
        backup_target="disque_externe",
        backup_target_chiffre=True,
        backup_target_source="",
        crypt_mapper="sauvegardes",
        crypt_mount="/mnt/sauvegardes",
    )
    assert page._contexte_commande(service)["backup_dir"] == "/mnt/sauvegardes"
    page.deleteLater()


def test_v2_rafraichir_ne_fait_pas_clignoter_la_fiche(tmp_path, qapp):
    """Relire la liste ne doit ni passer par une fiche vide, ni reconstruire
    les boutons de commandes quand rien n'a changé."""
    page, _ouverts = _page_v2(tmp_path, qapp, avec_commande=True)
    nextcloud = regrouper_applications(
        _conteneurs(
            '{"Names":"cloud-app","Image":"nextcloud:31","State":"running",'
            '"Labels":"com.docker.compose.project=cloud"}'
        )
    )[0]
    outil = page._applications[0]
    page._applications = [outil, nextcloud]
    page._remplir_liste()
    page.set_params(application_id="stack:nextcloud")
    assert page._outils_stack.currentWidget() is page._nextcloud_page

    bascules = []
    page._outils_stack.currentChanged.connect(bascules.append)
    page._remplir_liste()
    assert bascules == []
    assert page._outils_stack.currentWidget() is page._nextcloud_page

    page._liste.setCurrentRow(
        [a.identifiant for a in page._applications].index(outil.identifiant)
    )
    boutons = list(page._boutons_commandes)
    assert boutons
    page._afficher_selection(page._liste.currentRow())
    page._remplir_liste()
    assert page._boutons_commandes == boutons
    page.deleteLater()


def test_renommage_commande_et_validations():
    from modules.applications_v1 import commande_renommage, nom_renommage_normalise

    commande = commande_renommage("/opt/stacks/app/config", "config-old")
    assert commande.startswith("sudo sh -c ")
    assert "mv -T -n --" in commande and "realpath -e" in commande
    assert "rm " not in commande
    assert "/opt/stacks/app/config-old" in commande
    # Normalisation de la saisie : NFC, blancs (dont insécables) retirés autour.
    assert nom_renommage_normalise(" Créa ") == "Créa"
    for mauvais in ("", " ", "..", "a/b", "config"):
        with pytest.raises(ValueError):
            commande_renommage("/opt/stacks/app/config", mauvais)
    for refuse in ("/etc/passwd", "/opt/stacks/app", "relatif"):
        with pytest.raises(ValueError):
            commande_renommage(refuse, "autre")


@pytest.mark.skipif(
    not __import__("shutil").which("sh") or __import__("os").name == "nt",
    reason="script serveur rejoué seulement sous un shell POSIX",
)
def test_renommage_script_rejoue(tmp_path, tmp_hors_systeme):
    """Rejoue le script serveur (sans sudo ni Docker) dans une fausse zone de stacks."""
    import shlex
    import subprocess

    from modules.applications_v1 import commande_renommage

    zone = tmp_path / "stacks"
    (zone / "app" / "data").mkdir(parents=True)
    (zone / "app" / "data" / "f.txt").write_text("x", encoding="utf-8")
    (zone / "app" / "pris.txt").write_text("y", encoding="utf-8")

    def lancer(chemin, nom):
        script = shlex.split(commande_renommage(str(chemin), nom, str(zone)))[3]
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True)

    assert lancer(zone / "app" / "data", "donnees").returncode == 0
    assert (zone / "app" / "donnees" / "f.txt").read_text() == "x"
    with pytest.raises(ValueError):
        lancer(zone / "app" / "donnees" / "f.txt", "../pris.txt")
    refus = lancer(zone / "app" / "donnees", "pris.txt")
    assert refus.returncode == 3 and "déjà" in refus.stderr
    assert (zone / "app" / "pris.txt").read_text() == "y"


# ------------------------------- collecteur Glances arrêté exprès (14/12/2026)
def _ps(nom, etat):
    return SimpleNamespace(
        name=nom, state=etat, running=etat == "running", health=""
    )


def test_collecteur_glances_arrete_n_est_pas_attendu():
    glances = _ps("glances", "running")
    collecteur = _ps("glances_historique", "exited")
    application = applications_v1.ApplicationVue(
        "stack:glances", "Glances", (glances, collecteur)
    )
    assert conteneurs_attendus(application) == (glances,)
    assert etat_application(application) == ("active", "ok")


def test_collecteur_glances_en_marche_reste_attendu():
    application = applications_v1.ApplicationVue(
        "stack:glances", "Glances",
        (_ps("glances", "running"), _ps("glances_historique", "running")),
    )
    assert len(conteneurs_attendus(application)) == 2


def test_collecteur_seul_n_est_jamais_retire():
    # Une application ne se retrouve jamais sans conteneur.
    seul = _ps("glances_historique", "exited")
    application = applications_v1.ApplicationVue("conteneur:x", "x", (seul,))
    assert conteneurs_attendus(application) == (seul,)
    assert etat_application(application) == ("arrêtée", "warning")
