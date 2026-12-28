"""Import d'un export sur un autre PC (28/12/2026) — logique sans Qt.

Constat de Yannis : après « Importer un export… », le mot de passe du coffre
était demandé au lancement suivant, mais l'application démarrait sans serveur.
La fenêtre en cours gardait la configuration d'avant l'import en mémoire, et
son prochain enregistrement réécrivait un config.json vierge par-dessus.
"""
import io
import json
import zipfile

from core.config import Config
from core.fichiers_proteges import importer_zip, lire_json
from core.profils import rattacher_cles_importees


def _zip(fichiers: dict[str, bytes]) -> bytes:
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as zf:
        for nom, donnees in fichiers.items():
            zf.writestr(nom, donnees)
    return tampon.getvalue()


def _config_importee() -> bytes:
    return json.dumps({
        "version": 2,
        "profil_actif": "ancienpc",
        "global": {},
        "profils": [{"id": "ancienpc", "nom": "Serveur maison", "host": "10.0.0.9",
                     "key_path": r"C:\Users\ancien\.ssh\gestionnaire_serveur\id_ed25519"}],
    }).encode("utf-8")


# ------------------------------------------------------ cause du profil vide
def test_sans_relecture_un_enregistrement_ecrase_l_import(tmp_path):
    """Le bug tel qu'il se produisait : on le garde pour qu'il reste compris."""
    chemin = str(tmp_path / "config.json")
    config = Config(chemin)               # PC neuf : configuration vierge
    config.save()
    importer_zip(_zip({"config.json": _config_importee()}), str(tmp_path))
    config.set("refresh_seconds", 15)     # « Enregistrer » des Réglages, par ex.
    relu = lire_json(chemin)
    assert [p["id"] for p in relu["profils"]] != ["ancienpc"]


def test_apres_relecture_un_enregistrement_garde_l_import(tmp_path):
    chemin = str(tmp_path / "config.json")
    config = Config(chemin)
    config.save()
    importer_zip(_zip({"config.json": _config_importee()}), str(tmp_path))
    config.load()                          # ce que fait désormais l'import
    config.set("refresh_seconds", 15)
    relu = lire_json(chemin)
    assert [p["id"] for p in relu["profils"]] == ["ancienpc"]
    assert relu["profils"][0]["host"] == "10.0.0.9"


# -------------------------------------------- clés SSH venues de l'ancien PC
def _absent(_chemin):
    return False


def test_cle_importee_remplace_un_chemin_de_l_ancien_pc():
    profils = [{"id": "p1",
                "key_path": r"C:\Users\ancien\.ssh\gestionnaire_serveur\id_ed25519",
                "dropbear_key_path": ""}]
    importees = [r"D:\Appli\cles\id_ed25519", r"D:\Appli\cles\id_ed25519.pub"]
    assert rattacher_cles_importees(profils, importees, _absent) == {
        "p1": {"key_path": r"D:\Appli\cles\id_ed25519"}}


def test_chemin_qui_existe_ici_n_est_jamais_touche():
    profils = [{"id": "p1", "key_path": "/home/moi/.ssh/id_ed25519"}]
    assert rattacher_cles_importees(
        profils, ["/appli/cles/id_ed25519"], lambda _c: True) == {}


def test_nom_compare_sans_casse_ni_espace_insecable():
    profils = [{"id": "p1", "key_path": "C:\\Users\\a\\.ssh\\ID_Gestionnaire\u00a0"}]
    corrections = rattacher_cles_importees(
        profils, ["/appli/cles/id_gestionnaire"], _absent)
    assert corrections == {"p1": {"key_path": "/appli/cles/id_gestionnaire"}}


def test_homonymes_desambiguises_par_l_export_restent_tels_quels():
    """L'export a suffixé « -2 » une seconde clé du même nom : impossible de
    savoir laquelle était laquelle, on ne devine pas."""
    profils = [{"id": "p1", "key_path": r"C:\a\.ssh\id_gestionnaire"},
               {"id": "p2", "dropbear_key_path": r"C:\a\cles\id_gestionnaire"}]
    importees = ["/appli/cles/id_gestionnaire", "/appli/cles/id_gestionnaire-2"]
    assert rattacher_cles_importees(profils, importees, _absent) == {}


def test_aucune_cle_importee_rien_a_corriger():
    profils = [{"id": "p1", "key_path": r"C:\a\.ssh\id_ed25519"}]
    assert rattacher_cles_importees(profils, [], _absent) == {}


def test_vrai_nom_en_chiffres_ne_rend_pas_l_autre_ambigu():
    """id_ed25519-2024 est cité tel quel par un profil : ce n'est pas un
    suffixe d'export, id_ed25519 reste rattaché."""
    profils = [{"id": "p1", "key_path": r"C:\a\.ssh\id_ed25519"},
               {"id": "p2", "key_path": r"C:\a\.ssh\id_ed25519-2024"}]
    importees = ["/appli/cles/id_ed25519", "/appli/cles/id_ed25519-2024"]
    assert rattacher_cles_importees(profils, importees, _absent) == {
        "p1": {"key_path": "/appli/cles/id_ed25519"},
        "p2": {"key_path": "/appli/cles/id_ed25519-2024"}}
