"""Tests de la brique 18 (fichiers locaux) — module pur, sans Qt.

Couvre : aller-retour protégé (trousseau factice posé par conftest.py, jamais le
vrai trousseau ; DPAPI simulée pour la migration), lecture d'un
fichier en clair puis protection transparente, repli en clair quand la protection
est indisponible, enveloppe illisible mise de côté sans perte, emplacement du
dossier de données (dev et gelé), et export en clair.
"""
import base64
import io
import json
import os
import sys
import zipfile

import pytest

from core import fichiers_proteges as fp
from core.fichiers_proteges import (
    chiffrer_export,
    cles_locales,
    contenu_zip,
    dechiffrer_export,
    dossier_donnees,
    ecrire_json,
    exporter_en_clair,
    fichiers_locaux,
    importer_zip,
    lire_json,
    protection_disponible,
    renommages_illisibles,
)

DONNEES = {"host": "192.168.1.94", "stacks_dir": "/opt/stacks", "port": 22}


@pytest.fixture
def sans_protection(monkeypatch):
    """Force le repli « en clair » (comportement des systèmes non Windows)."""
    monkeypatch.setattr(fp, "_disponible", False)
    return None


def _brut(chemin):
    with open(chemin, encoding="utf-8") as fh:
        return fh.read()


# =========================================================== aller-retour
def test_aller_retour(tmp_path):
    chemin = str(tmp_path / "config.json")
    ecrire_json(chemin, DONNEES)
    assert lire_json(chemin) == DONNEES


@pytest.mark.skipif(not protection_disponible(), reason="protection indisponible ici")
def test_le_fichier_protege_ne_montre_rien_en_clair(tmp_path):
    chemin = str(tmp_path / "config.json")
    ecrire_json(chemin, DONNEES)
    contenu = _brut(chemin)
    assert '"_protege": "trousseau"' in contenu
    assert "192.168.1.94" not in contenu
    assert "/opt/stacks" not in contenu


def test_fichier_absent_donne_none(tmp_path):
    assert lire_json(str(tmp_path / "absent.json")) is None


def test_json_corrompu_donne_none(tmp_path):
    chemin = str(tmp_path / "config.json")
    with open(chemin, "w", encoding="utf-8") as fh:
        fh.write("{ ceci n'est pas du JSON")
    assert lire_json(chemin) is None


# ================================================ migration clair → protégé
def test_fichier_en_clair_est_lu_puis_protege(tmp_path):
    chemin = str(tmp_path / "config.json")
    with open(chemin, "w", encoding="utf-8") as fh:
        json.dump(DONNEES, fh)

    assert lire_json(chemin) == DONNEES          # lecture de l'ancien format
    if protection_disponible():
        contenu = _brut(chemin)
        assert '"_protege": "trousseau"' in contenu  # ré-écrit protégé sur-le-champ
        assert "192.168.1.94" not in contenu
        assert lire_json(chemin) == DONNEES      # et toujours relisible


def test_repli_en_clair_quand_indisponible(tmp_path, sans_protection):
    chemin = str(tmp_path / "config.json")
    ecrire_json(chemin, DONNEES)
    contenu = _brut(chemin)
    assert "_protege" not in contenu
    assert "192.168.1.94" in contenu
    assert lire_json(chemin) == DONNEES


# ====================================================== enveloppe illisible
def test_enveloppe_illisible_est_mise_de_cote(tmp_path):
    chemin = str(tmp_path / "config.json")
    with open(chemin, "w", encoding="utf-8") as fh:
        json.dump({"_protege": "dpapi", "donnees": "pas du base64 !!"}, fh)
    avant = len(renommages_illisibles())

    assert lire_json(chemin) is None
    assert not os.path.exists(chemin)            # jamais écrasé…
    mis_de_cote = renommages_illisibles()
    assert len(mis_de_cote) == avant + 1
    assert os.path.exists(mis_de_cote[-1])       # …seulement renommé
    assert ".illisible-" in mis_de_cote[-1]


def test_blob_altere_est_mis_de_cote(tmp_path):
    chemin = str(tmp_path / "config.json")
    with open(chemin, "w", encoding="utf-8") as fh:
        json.dump({"_protege": "dpapi", "donnees": "AQIDBA=="}, fh)  # base64 valide, blob faux
    assert lire_json(chemin) is None
    assert not os.path.exists(chemin)


# ======================================================= dossier de données
def test_dossier_donnees_en_developpement():
    racine = os.path.dirname(os.path.dirname(os.path.abspath(fp.__file__)))
    assert dossier_donnees() == racine


def test_dossier_donnees_compile_nuitka(monkeypatch, tmp_path):
    """Mode portable (brique 61) : compilé, le dossier de données est celui de l'exe."""
    exe = tmp_path / "GestionnaireServeur.exe"
    monkeypatch.setattr(sys.modules["__main__"], "__compiled__", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert dossier_donnees() == str(tmp_path)


def test_dossier_donnees_ignore_sys_frozen(monkeypatch):
    """`sys.frozen` est un attribut PyInstaller : Nuitka ne le pose jamais, il
    ne doit donc jamais faire basculer ce module en mode « gelé » (bug trouvé
    le 27/08/2026 : ce module croyait `sys.frozen` alors que le build réel se
    fait avec Nuitka, qui ne le pose pas)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert dossier_donnees() == fp._RACINE_PROJET


# ================================================================== export
def _preparer_dossier(racine):
    ecrire_json(os.path.join(racine, "config.json"), DONNEES)
    ecrire_json(os.path.join(racine, "known_hosts.json"), {"srv": {"type": "ssh-ed25519"}})
    ecrire_json(os.path.join(racine, "profils", "a1b2c3d4", "services.json"),
                [{"id": "kuma", "nom": "Uptime Kuma"}])
    with open(os.path.join(racine, "vault.enc"), "wb") as fh:
        fh.write(b"chiffre-par-le-mot-de-passe-maitre")


def test_fichiers_locaux_couvre_racine_et_profils(tmp_path):
    _preparer_dossier(str(tmp_path))
    relatifs = {relatif for _, relatif in fichiers_locaux(str(tmp_path))}
    assert relatifs == {
        "config.json", "known_hosts.json", "vault.enc",
        "profils/a1b2c3d4/services.json",
    }


@pytest.mark.skipif(not protection_disponible(), reason="protection indisponible ici")
def test_proteger_existants_rattrape_les_fichiers_en_clair(tmp_path):
    racine = str(tmp_path)
    # Un fichier que l'appli ne relit jamais d'elle-même (copie de migration).
    bak = os.path.join(racine, "config.json.bak-v1")
    with open(bak, "w", encoding="utf-8") as fh:
        json.dump(DONNEES, fh)
    ecrire_json(os.path.join(racine, "config.json"), DONNEES)   # déjà protégé

    traites = fp.proteger_existants(racine)
    assert traites == ["config.json.bak-v1"]        # le protégé n'est pas retouché
    contenu = _brut(bak)
    assert '"_protege": "trousseau"' in contenu
    assert "192.168.1.94" not in contenu
    assert lire_json(bak) == DONNEES

    # Idempotent : un second passage ne retouche plus rien.
    assert fp.proteger_existants(racine) == []


def test_export_en_clair(tmp_path):
    racine = tmp_path / "donnees"
    racine.mkdir()
    _preparer_dossier(str(racine))
    cible = str(tmp_path / "export.zip")

    inclus = exporter_en_clair(cible, str(racine))
    assert "config.json" in inclus

    with zipfile.ZipFile(cible) as zf:
        contenu = json.loads(zf.read("config.json").decode("utf-8"))
        assert contenu == DONNEES                       # déchiffré, fidèle
        services = json.loads(zf.read("profils/a1b2c3d4/services.json").decode("utf-8"))
        assert services[0]["nom"] == "Uptime Kuma"      # arborescence préservée
        # Le coffre voyage tel quel, sans être déchiffré.
        assert zf.read("vault.enc") == b"chiffre-par-le-mot-de-passe-maitre"


# ============================================================ clés (brique 66)
def _paire(dossier, nom):
    """Crée un faux couple clé privée / .pub et rend le chemin de la privée."""
    prive = os.path.join(dossier, nom)
    os.makedirs(dossier, exist_ok=True)
    with open(prive, "w", encoding="utf-8") as fh:
        fh.write("-----BEGIN OPENSSH PRIVATE KEY-----\nfaux\n")
    with open(prive + ".pub", "w", encoding="utf-8") as fh:
        fh.write(f"ssh-ed25519 AAAA {nom}\n")
    return prive


def test_cles_locales_prend_la_privee_et_le_pub(tmp_path):
    prive = _paire(str(tmp_path / ".ssh"), "id_gestionnaire")
    couples = cles_locales([prive, "", "  ", "/absent/id_rsa"])
    cibles = sorted(cible for _, cible in couples)
    assert cibles == ["cles/id_gestionnaire", "cles/id_gestionnaire.pub"]


def test_cles_locales_ignore_vide_absent_et_doublon(tmp_path):
    prive = _paire(str(tmp_path / ".ssh"), "id_gestionnaire")
    assert cles_locales([]) == []
    assert cles_locales(["", None, "/n/existe/pas"]) == []
    # Même chemin deux fois → un seul couple (privée + .pub).
    assert len(cles_locales([prive, prive])) == 2


def test_cles_locales_homonymes_ne_secrasent_pas(tmp_path):
    a = _paire(str(tmp_path / ".ssh"), "id_gestionnaire")
    b = _paire(str(tmp_path / "donnees" / "cles"), "id_gestionnaire")
    cibles = sorted(cible for _, cible in cles_locales([a, b]))
    # Quatre fichiers distincts, aucun nom réutilisé.
    assert len(cibles) == len(set(cibles)) == 4
    assert "cles/id_gestionnaire" in cibles
    assert any(c.startswith("cles/id_gestionnaire-2") for c in cibles)


def test_export_sans_cles_est_identique_a_avant_la_brique(tmp_path):
    racine = tmp_path / "donnees"
    racine.mkdir()
    _preparer_dossier(str(racine))
    prive = _paire(str(tmp_path / ".ssh"), "id_gestionnaire")

    ancien = str(tmp_path / "ancien.zip")
    nouveau = str(tmp_path / "nouveau.zip")
    exporter_en_clair(ancien, str(racine))                       # défaut : cles=None
    exporter_en_clair(nouveau, str(racine), cles=None)
    with zipfile.ZipFile(ancien) as za, zipfile.ZipFile(nouveau) as zn:
        assert za.namelist() == zn.namelist()
        assert "cles/id_gestionnaire" not in za.namelist()
    # cles= fourni mais explicitement None ne change rien, même avec une clé sur le disque.
    assert prive


def test_export_avec_cles_les_embarque(tmp_path):
    racine = tmp_path / "donnees"
    racine.mkdir()
    _preparer_dossier(str(racine))
    prive = _paire(str(tmp_path / ".ssh"), "id_gestionnaire")
    cible = str(tmp_path / "export.zip")

    couples = cles_locales([prive])
    inclus = exporter_en_clair(cible, str(racine), cles=couples)
    assert "cles/id_gestionnaire" in inclus
    with zipfile.ZipFile(cible) as zf:
        assert "cles/id_gestionnaire.pub" in zf.namelist()
        assert zf.read("cles/id_gestionnaire").startswith(b"-----BEGIN OPENSSH")
        assert "config.json" in zf.namelist()           # le reste de l'export est intact


# ======================================================= export chiffré
def test_chiffrer_dechiffrer_aller_retour():
    original = b"contenu-du-zip-en-clair"
    chiffre = chiffrer_export(original, "correct horse battery staple")
    assert chiffre.startswith(fp._EXPORT_MAGIC)
    assert original not in chiffre                     # rien de lisible en clair
    assert dechiffrer_export(chiffre, "correct horse battery staple") == original


def test_dechiffrer_mauvais_mot_de_passe_rend_none():
    chiffre = chiffrer_export(b"contenu", "bon-mot-de-passe")
    assert dechiffrer_export(chiffre, "mauvais-mot-de-passe") is None


def test_dechiffrer_format_non_reconnu_rend_none():
    assert dechiffrer_export(b"pas-notre-format-du-tout", "peu-importe") is None
    assert dechiffrer_export(b"", "peu-importe") is None


def test_chiffrer_sel_different_a_chaque_appel():
    # Un sel figé rendrait deux exports du même mot de passe indiscernables.
    a = chiffrer_export(b"x", "mdp")
    b = chiffrer_export(b"x", "mdp")
    assert a != b


def test_exporter_en_clair_avec_mot_de_passe_produit_un_conteneur_chiffre(tmp_path):
    racine = tmp_path / "donnees"
    racine.mkdir()
    _preparer_dossier(str(racine))
    cible = str(tmp_path / "export.gs-export")

    inclus = exporter_en_clair(cible, str(racine), mot_de_passe="secret-de-migration")
    assert "config.json" in inclus

    with open(cible, "rb") as fh:
        contenu = fh.read()
    assert contenu.startswith(fp._EXPORT_MAGIC)
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(cible)                          # plus un zip lisible tel quel

    zip_bytes = dechiffrer_export(contenu, "secret-de-migration")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        contenu_config = json.loads(zf.read("config.json").decode("utf-8"))
        assert contenu_config == DONNEES

    assert dechiffrer_export(contenu, "mauvais-mot-de-passe") is None


def test_exporter_en_clair_sans_mot_de_passe_est_inchange(tmp_path):
    # Non-régression : `mot_de_passe=None` (le défaut) garde le comportement
    # d'avant — un zip standard, directement lisible.
    racine = tmp_path / "donnees"
    racine.mkdir()
    _preparer_dossier(str(racine))
    cible = str(tmp_path / "export.zip")

    exporter_en_clair(cible, str(racine))
    with zipfile.ZipFile(cible) as zf:
        assert "config.json" in zf.namelist()


# ========================================================= import (aller-retour)
def _construire_zip(entrees: dict) -> bytes:
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as zf:
        for nom, donnees in entrees.items():
            zf.writestr(nom, donnees)
    return tampon.getvalue()


def test_contenu_zip_liste_les_fichiers():
    zip_bytes = _construire_zip({"config.json": b"{}", "profils/x/services.json": b"[]"})
    assert set(contenu_zip(zip_bytes)) == {"config.json", "profils/x/services.json"}


def test_contenu_zip_corrompu_rend_none():
    assert contenu_zip(b"pas-un-zip-du-tout") is None


def test_importer_zip_ecrit_dans_le_dossier(tmp_path):
    zip_bytes = _construire_zip({
        "config.json": b'{"host": "1.2.3.4"}',
        "profils/x/services.json": b"[]",
    })
    ecrits = importer_zip(zip_bytes, str(tmp_path))
    assert set(ecrits) == {"config.json", "profils/x/services.json"}
    assert (tmp_path / "config.json").read_bytes() == b'{"host": "1.2.3.4"}'
    assert (tmp_path / "profils" / "x" / "services.json").read_bytes() == b"[]"


def test_importer_zip_refuse_le_zip_slip(tmp_path):
    # Une entrée qui s'échappe du dossier cible ne doit RIEN écrire, ni elle
    # ni les entrées légitimes du même zip.
    zip_bytes = _construire_zip({
        "config.json": b"{}",
        "../evil.txt": b"mechant",
    })
    with pytest.raises(ValueError):
        importer_zip(zip_bytes, str(tmp_path))
    assert not (tmp_path.parent / "evil.txt").exists()
    assert not (tmp_path / "config.json").exists()


def test_export_puis_import_aller_retour(tmp_path):
    """Bout en bout : exporter_en_clair (chiffré) -> dechiffrer_export ->
    importer_zip reproduit exactement les fichiers d'origine dans un dossier
    neuf — le parcours réel d'une migration de PC."""
    source = tmp_path / "source"
    source.mkdir()
    _preparer_dossier(str(source))
    cible = str(tmp_path / "export.gs-export")
    exporter_en_clair(cible, str(source), mot_de_passe="mdp-migration")

    with open(cible, "rb") as fh:
        contenu = fh.read()
    zip_bytes = dechiffrer_export(contenu, "mdp-migration")
    assert zip_bytes is not None

    destination = tmp_path / "destination"
    destination.mkdir()
    ecrits = importer_zip(zip_bytes, str(destination))
    assert "config.json" in ecrits
    assert "profils/a1b2c3d4/services.json" in ecrits
    contenu_config = json.loads((destination / "config.json").read_text(encoding="utf-8"))
    assert contenu_config == DONNEES


# ============================================== trousseau du système (05/12/2026)
# Le trousseau factice posé par conftest.py (jamais ré-importé ici : un second
# import de conftest créerait un second trousseau et rebrancherait le module).
TROUSSEAU_FACTICE = fp._backend_trousseau()


@pytest.fixture
def dpapi_simulee(monkeypatch):
    """DPAPI factice (réversible, reconnaissable) : la migration se teste partout."""
    monkeypatch.setattr(fp, "_proteger", lambda data: b"DP" + data[::-1])
    monkeypatch.setattr(
        fp, "_deproteger",
        lambda blob: blob[2:][::-1] if blob.startswith(b"DP") else None)
    monkeypatch.setattr(fp, "_tester_dpapi", lambda: True)


def _enveloppe_dpapi(chemin, donnees):
    """Écrit un fichier au format DPAPI d'avant le 05/12/2026 (DPAPI simulée)."""
    brut = json.dumps(donnees).encode("utf-8")
    with open(chemin, "w", encoding="utf-8") as fh:
        json.dump({"_protege": "dpapi",
                   "donnees": base64.b64encode(fp._proteger(brut)).decode()}, fh)


def test_la_cle_est_creee_une_fois_puis_reutilisee(tmp_path):
    TROUSSEAU_FACTICE.entrees.clear()
    ecrire_json(str(tmp_path / "a.json"), DONNEES)
    cle = TROUSSEAU_FACTICE.entrees[("GestionnaireServeur", "cle-fichiers-locaux")]
    # Nouvelle « session » : la même clé est relue, pas recréée.
    fp._cle_trousseau = None
    fp._mecanisme_calcule = False
    assert lire_json(str(tmp_path / "a.json")) == DONNEES
    assert TROUSSEAU_FACTICE.entrees[("GestionnaireServeur", "cle-fichiers-locaux")] == cle


def test_une_panne_du_trousseau_ne_cree_jamais_de_cle(tmp_path, monkeypatch):
    """Trousseau verrouillé ou refusé : on n'écrase pas la clé, on se replie."""
    TROUSSEAU_FACTICE.entrees.clear()
    TROUSSEAU_FACTICE.erreur = RuntimeError("trousseau verrouillé")
    monkeypatch.setattr(fp, "_tester_dpapi", lambda: False)
    assert protection_disponible() is False
    assert TROUSSEAU_FACTICE.entrees == {}
    chemin = str(tmp_path / "config.json")
    ecrire_json(chemin, DONNEES)                  # repli en clair
    assert "192.168.1.94" in _brut(chemin)


def test_cle_inexploitable_jamais_ecrasee(monkeypatch):
    entree = ("GestionnaireServeur", "cle-fichiers-locaux")
    TROUSSEAU_FACTICE.entrees[entree] = "pas une clé"
    monkeypatch.setattr(fp, "_tester_dpapi", lambda: False)
    try:
        assert protection_disponible() is False
        assert TROUSSEAU_FACTICE.entrees[entree] == "pas une clé"
    finally:
        TROUSSEAU_FACTICE.entrees.clear()


def test_sans_trousseau_windows_retombe_sur_dpapi(tmp_path, monkeypatch, dpapi_simulee):
    monkeypatch.setattr(fp, "_backend_trousseau", lambda: None)
    assert fp.mecanisme_actif() == "dpapi"
    chemin = str(tmp_path / "config.json")
    ecrire_json(chemin, DONNEES)
    assert '"_protege": "dpapi"' in _brut(chemin)
    assert lire_json(chemin) == DONNEES


def test_enveloppe_dpapi_migree_vers_le_trousseau(tmp_path, dpapi_simulee):
    chemin = str(tmp_path / "config.json")
    _enveloppe_dpapi(chemin, DONNEES)

    assert lire_json(chemin) == DONNEES                  # lue sans perte…
    contenu = _brut(chemin)
    assert '"_protege": "trousseau"' in contenu          # …puis ré-écrite
    assert "192.168.1.94" not in contenu
    assert lire_json(chemin) == DONNEES


def test_dpapi_illisible_reste_mise_de_cote(tmp_path, dpapi_simulee):
    """Enveloppe DPAPI d'un autre compte : rien n'est écrasé ni migré."""
    chemin = str(tmp_path / "config.json")
    with open(chemin, "w", encoding="utf-8") as fh:
        json.dump({"_protege": "dpapi", "donnees": "AQIDBA=="}, fh)
    assert lire_json(chemin) is None
    assert not os.path.exists(chemin)
    assert os.path.exists(renommages_illisibles()[-1])


def test_proteger_existants_migre_aussi_les_enveloppes_dpapi(tmp_path, dpapi_simulee):
    racine = str(tmp_path)
    _enveloppe_dpapi(os.path.join(racine, "known_hosts.json"), {"srv": "cle"})
    ecrire_json(os.path.join(racine, "config.json"), DONNEES)     # déjà trousseau

    assert fp.proteger_existants(racine) == ["known_hosts.json"]
    assert '"_protege": "trousseau"' in _brut(os.path.join(racine, "known_hosts.json"))
    assert fp.proteger_existants(racine) == []


def test_jeton_trousseau_altere_est_mis_de_cote(tmp_path):
    chemin = str(tmp_path / "config.json")
    with open(chemin, "w", encoding="utf-8") as fh:
        json.dump({"_protege": "trousseau", "donnees": "jeton-faux"}, fh)
    assert lire_json(chemin) is None
    assert not os.path.exists(chemin)


# ----------------------------------------------------------------------------
# Relance de l'appli (redémarrage après changement de thème, découverte --fake)
# ----------------------------------------------------------------------------
def test_relance_compilee_ne_repasse_pas_le_chemin_de_l_executable():
    from core.fichiers_proteges import commande_relance

    programme, arguments = commande_relance(
        gele=True, executable="C:/Appli/GestionnaireServeur.exe",
        argv=["C:/Appli/GestionnaireServeur.exe", "--fake"])
    assert programme == "C:/Appli/GestionnaireServeur.exe"
    assert arguments == ["--fake"]


def test_relance_en_developpement_passe_main_py_a_l_interpreteur():
    from core.fichiers_proteges import commande_relance

    programme, arguments = commande_relance(
        gele=False, executable="python", argv=["main.py"])
    assert programme == "python"
    assert arguments == [os.path.abspath("main.py")]


def test_relance_avec_options_remplace_celles_du_lancement():
    from core.fichiers_proteges import commande_relance

    _, arguments = commande_relance(
        ["--fake"], gele=True, executable="appli", argv=["appli", "--smoke"])
    assert arguments == ["--fake"]
