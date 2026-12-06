"""Explorateur de fichiers commun (27/11/2026) : logique pure et commandes serveur."""
import os
import shlex
import shutil
import subprocess
from datetime import datetime

import pytest

from core import liste_fichiers as lf
from core.ssh import FakeSshService
from modules.applications_v1 import (
    commande_creation_dossier,
    commande_preparation_telechargement_multiple,
    commande_suppression_dossier_vide,
    commande_suppression_elements,
    commande_suppression_fichier,
)

SHELL_POSIX = pytest.mark.skipif(
    not shutil.which("sh") or os.name == "nt",
    reason="script serveur rejoué seulement sous un shell POSIX",
)


# ------------------------------------------------------------ logique pure
def test_dates_toujours_au_format_jj_mm_aaaa():
    assert lf.date_fr("2026-09-08 09:00") == "08/09/2026 09:00"
    assert lf.date_fr("2026-09-08 09:00:12.5") == "08/09/2026 09:00"
    assert lf.date_fr("2026-09-08") == "08/09/2026"
    assert lf.date_fr("08/09/2026 09:00") == "08/09/2026 09:00"
    # Format inconnu (vieux serveur FTP) : rendu tel quel, jamais deviné.
    assert lf.date_fr("Nov 27 10:00") == "Nov 27 10:00"
    assert lf.date_fr("") == ""
    instant = datetime(2026, 11, 27, 22, 5).timestamp()
    assert lf.date_depuis_horodatage(f"{instant:.6f}") == "27/11/2026 22:05"
    for illisible in ("", "abc", "0", None):
        assert lf.date_depuis_horodatage(illisible) == ""


def test_recherche_ignore_casse_accents_et_espaces_insecables():
    assert lf.correspond("Été 2026.mkv", "ete 2026")
    assert lf.correspond("ÉTÉ 2026", "été 2026")
    assert lf.correspond("Photos de vacances", "  VACANCES ")
    assert lf.correspond("n'importe quoi", "")
    assert not lf.correspond("documents", "photo")


def test_tri_garde_les_dossiers_devant():
    elements = [
        lf.ElementFichier("b.txt", "f", "/x/b.txt", taille=10, horodatage=3),
        lf.ElementFichier("Zeta", "d", "/x/Zeta", horodatage=1),
        lf.ElementFichier("a.txt", "f", "/x/a.txt", taille=500, horodatage=2),
        lf.ElementFichier("alpha", "d", "/x/alpha", horodatage=4),
    ]
    assert [e.nom for e in lf.trier(elements)] == ["alpha", "Zeta", "a.txt", "b.txt"]
    par_taille = lf.trier(elements, lf.COL_TAILLE, decroissant=True)
    assert [e.nom for e in par_taille][2:] == ["a.txt", "b.txt"]
    assert all(e.est_dossier for e in par_taille[:2])


def test_droits_lisibles_et_place():
    assert lf.droits_lisibles("755") == "rwxr-xr-x"
    assert lf.droits_lisibles("0644") == "rw-r--r--"
    assert lf.droits_lisibles(0o100600) == "rw-------"
    assert lf.droits_lisibles("") == "" and lf.droits_lisibles("zz") == ""
    assert lf.place_lisible("1048576", "4194304") == "1,0 Go libres sur 4,0 Go"
    assert lf.place_lisible("", "10") == ""


def test_fil_ariane_ne_sort_pas_de_la_racine():
    assert lf.fil_ariane("/srv/data/films/2026", "/srv/data") == [
        ("/srv/data", "/srv/data"),
        ("films", "/srv/data/films"),
        ("2026", "/srv/data/films/2026"),
    ]
    assert lf.fil_ariane("/etc", "/srv/data") == [("/srv/data", "/srv/data")]
    assert lf.fil_ariane("/", "/") == [("/", "/")]
    assert lf.fil_ariane("/a/b", "/")[-1] == ("b", "/a/b")


# ------------------------------------------------------ commandes serveur
def test_nouvelles_commandes_refusent_hors_zone_et_sans_rm_r():
    for commande in (
        commande_creation_dossier("/opt/stacks/app/nouveau"),
        commande_suppression_dossier_vide("/opt/stacks/app/vide"),
        commande_suppression_elements(["/opt/stacks/app/a.txt"], ["/opt/stacks/app/vide"]),
        commande_preparation_telechargement_multiple("/opt/stacks/app", ["a", "b c"]),
    ):
        assert commande.startswith("sudo sh -c ")
        assert "rm -r" not in commande and "rm -rf" not in commande
    for refuse in ("/etc/nouveau", "/opt/stacks/app", "relatif"):
        with pytest.raises(ValueError):
            commande_creation_dossier(refuse)
        with pytest.raises(ValueError):
            commande_suppression_dossier_vide(refuse)
    with pytest.raises(ValueError):
        commande_suppression_elements([], [])
    with pytest.raises(ValueError):
        commande_preparation_telechargement_multiple("/opt/stacks/app", ["../etc"])
    # Disque de données : point de montage lui-même refusé, intérieur accepté.
    assert "mountpoint -q" in commande_creation_dossier("/mnt/donnees/x", disque="/mnt/donnees")
    with pytest.raises(ValueError):
        commande_creation_dossier("/mnt/donnees", disque="/mnt/donnees")


def test_nouvelles_commandes_ont_une_reponse_en_mode_simulation():
    for commande in (
        commande_creation_dossier("/opt/stacks/app/nouveau"),
        commande_suppression_dossier_vide("/mnt/donnees/vide", disque="/mnt/donnees"),
        commande_suppression_fichier("/opt/stacks/app/a.txt"),
        commande_suppression_elements(["/opt/stacks/app/a.txt"], ["/opt/stacks/app/vide"]),
        commande_preparation_telechargement_multiple("/opt/stacks/app", ["a", "b"]),
    ):
        trouve, corps, code = FakeSshService._match(commande)
        assert trouve and code == 0, commande
        # Aucune sortie de `docker ps` prise par erreur pour une réponse.
        assert "Command" not in corps


def _script(commande: str) -> str:
    return shlex.split(commande)[3]


def _lancer(commande: str):
    return subprocess.run(["sh", "-c", _script(commande)], capture_output=True, text=True)


@SHELL_POSIX
def test_scripts_rejoues_creation_et_suppression(tmp_path):
    zone = tmp_path / "stacks"
    (zone / "app" / "plein").mkdir(parents=True)
    (zone / "app" / "plein" / ".cache").write_text("x", encoding="utf-8")
    (zone / "app" / "vide").mkdir()
    (zone / "app" / "a.txt").write_text("a", encoding="utf-8")
    (zone / "app" / "b.txt").write_text("b", encoding="utf-8")
    z = str(zone)

    # Création : refusée si le nom est pris, sinon dossier 755.
    assert _lancer(commande_creation_dossier(f"{z}/app/neuf", z)).returncode == 0
    assert (zone / "app" / "neuf").is_dir()
    assert oct((zone / "app" / "neuf").stat().st_mode & 0o777) == "0o755"
    pris = _lancer(commande_creation_dossier(f"{z}/app/a.txt", z))
    assert pris.returncode == 3 and "déjà" in pris.stderr

    # Dossier non vide (fichier caché compris) : refusé, rien n'est touché.
    plein = _lancer(commande_suppression_dossier_vide(f"{z}/app/plein", z))
    assert plein.returncode == 3 and "pas vide" in plein.stderr
    assert (zone / "app" / "plein" / ".cache").exists()

    # Sélection : a.txt puis le dossier plein (refus) puis b.txt → arrêt au refus.
    arret = _lancer(commande_suppression_elements(
        [f"{z}/app/a.txt"], [f"{z}/app/plein", f"{z}/app/vide"], z
    ))
    assert arret.returncode == 3
    assert not (zone / "app" / "a.txt").exists()
    assert (zone / "app" / "vide").exists()  # après le refus : intact

    ok = _lancer(commande_suppression_elements([f"{z}/app/b.txt"], [f"{z}/app/vide"], z))
    assert ok.returncode == 0
    assert not (zone / "app" / "b.txt").exists() and not (zone / "app" / "vide").exists()


@SHELL_POSIX
def test_script_rejoue_archive_de_plusieurs_elements(tmp_path):
    import tarfile

    dossier = tmp_path / "donnees"
    (dossier / "sous dossier").mkdir(parents=True)
    (dossier / "sous dossier" / "f.txt").write_text("x", encoding="utf-8")
    (dossier / "note.txt").write_text("y", encoding="utf-8")
    resultat = _lancer(commande_preparation_telechargement_multiple(
        str(dossier), ["sous dossier", "note.txt"]
    ))
    assert resultat.returncode == 0, resultat.stderr
    archive = resultat.stdout.strip()
    try:
        assert archive.startswith("/tmp/gestionnaire-stockage.")
        with tarfile.open(archive) as tar:
            noms = sorted(tar.getnames())
        assert noms == ["note.txt", "sous dossier", "sous dossier/f.txt"]
    finally:
        os.remove(archive)


# ------------------------------------------- relecture du 27/11/2026 (soir)
def test_nom_decompose_garde_son_chemin_reel():
    """Un nom NFD (fréquent depuis un Mac) doit désigner le VRAI fichier."""
    import base64
    import unicodedata

    from modules.applications_v1 import parse_elements_stockage

    nfd = unicodedata.normalize("NFD", "été.txt")
    nfc = unicodedata.normalize("NFC", "été.txt")
    champs = ["R", "0", "", "", "", "d",
              "f", "3", "1788940800.0", "yannis", "644", nfd,
              "f", "4", "1788940800.0", "yannis", "644", nfc]
    sortie = base64.b64encode("".join(c + "\0" for c in champs).encode()).decode()
    chemins = {e.chemin for e in parse_elements_stockage(sortie, "/srv/data")}
    # Deux fichiers distincts sur le serveur → deux chemins distincts, chacun exact.
    assert chemins == {f"/srv/data/{nfd}", f"/srv/data/{nfc}"}


def test_grande_selection_tient_dans_un_argument():
    """Linux refuse un argument de plus de 128 Ko : 1 000 éléments doivent passer."""
    fichiers = [f"/opt/stacks/app/data/fichier-{i:04d}.log" for i in range(1000)]
    dossiers = [f"/opt/stacks/app/data/vide-{i:03d}" for i in range(100)]
    for disque in ("", "/mnt/donnees"):
        base = "/mnt/donnees/data" if disque else "/opt/stacks/app/data"
        commande = commande_suppression_elements(
            [f.replace("/opt/stacks/app/data", base) for f in fichiers],
            [d.replace("/opt/stacks/app/data", base) for d in dossiers],
            disque=disque,
        )
        assert len(_script(commande).encode()) < 128 * 1024
        assert "rm -r" not in commande
        trouve, _corps, code = FakeSshService._match(commande)
        assert trouve and code == 0


@SHELL_POSIX
def test_grande_selection_rejouee(tmp_path):
    zone = tmp_path / "stacks"
    (zone / "app").mkdir(parents=True)
    fichiers = []
    for i in range(300):
        f = zone / "app" / f"f-{i:03d} é.txt"
        f.write_text("x", encoding="utf-8")
        fichiers.append(str(f))
    (zone / "app" / "vide").mkdir()
    z = str(zone)
    resultat = _lancer(commande_suppression_elements(fichiers, [f"{z}/app/vide"], z))
    assert resultat.returncode == 0, resultat.stderr
    assert list((zone / "app").iterdir()) == []


def test_les_deux_explorateurs_ont_la_meme_barre():
    """Même barre (mots et ordre) dans l'explorateur du serveur et l'onglet FTP / SFTP."""
    import re
    from pathlib import Path

    racine = Path(__file__).resolve().parent.parent
    barre = ["Remonter", "Actualiser", "Nouveau", "Envoyer", "Actions"]
    for fichier, motif in (
        ("modules/applications_v1.py", r'QPushButton\("([^"]+)"\)'),
        ("modules/fichiers.py", r'self\._bouton\("([^"]+)"'),
    ):
        source = (racine / fichier).read_text(encoding="utf-8")
        libelles = re.findall(motif, source)
        positions = [libelles.index(m) for m in barre]
        assert positions == sorted(positions), (fichier, libelles)
    # Plus de vouvoiement dans l'onglet FTP / SFTP (l'explorateur tutoie).
    for fichier in ("modules/fichiers.py", "core/fichiers_distants.py"):
        source = (racine / fichier).read_text(encoding="utf-8")
        assert not re.search(r"\b(vous|votre|vos)\b", source, re.IGNORECASE), fichier
