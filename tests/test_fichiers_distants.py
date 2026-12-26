"""Tests de la brique 78 (client de fichiers FTP / FTPS / SFTP) — sans Qt, sans réseau.

Le protocole réseau lui-même (ftplib, paramiko) n'est pas rejoué ici : on teste ce
qui est de NOTRE responsabilité — chemins, parsing des listings, validation des
connexions, et le contrat des transferts (atomicité, annulation, pas de
suppression récursive) via le `ClientFactice`, qui lit et écrit de vrais fichiers.
"""
import os

import pytest

from core.fichiers_distants import (
    ClientFactice,
    Connexion,
    Entree,
    ErreurFichiers,
    TransfertAnnule,
    fil_ariane,
    formater_taille,
    joindre,
    nom_valide,
    normaliser,
    nouvel_id,
    parent,
    parser_liste_unix,
    parser_mlsd,
    trier,
    valider_connexion,
)


def _rien(fait, total):
    pass


def _jamais():
    return False


@pytest.fixture
def client():
    c = ClientFactice()
    c.connecter("ok")
    return c


# ================================================================== chemins
def test_normaliser():
    assert normaliser("") == "/"
    assert normaliser("www") == "/www"
    assert normaliser("/www/../logs//") == "/logs"
    assert normaliser("\\www\\images") == "/www/images"
    assert normaliser("/") == "/"


def test_joindre_et_parent():
    assert joindre("/www", "index.html") == "/www/index.html"
    assert joindre("/", "a") == "/a"
    assert parent("/www/images") == "/www"
    assert parent("/www") == "/"
    assert parent("/") == "/"


def test_joindre_ne_sort_pas_de_la_racine():
    # Un nom piégé ne peut pas remonter au-dessus de la racine du serveur.
    assert joindre("/", "../../etc") == "/etc"


def test_fil_ariane():
    assert fil_ariane("/") == [("/", "/")]
    assert fil_ariane("/www/images") == [("/", "/"), ("www", "/www"), ("images", "/www/images")]


@pytest.mark.parametrize("nom, valide", [
    ("rapport.pdf", True), ("mon dossier", True), ("", False), ("   ", False),
    (".", False), ("..", False), ("a/b", False), ("a\\b", False), ("a\nb", False),
])
def test_nom_valide(nom, valide):
    assert (nom_valide(nom) == "") is valide


def test_formater_taille():
    assert formater_taille(None) == ""
    assert formater_taille(0) == "0 o"
    assert formater_taille(1023) == "1023 o"
    assert formater_taille(1536) == "1,5 Ko"
    assert formater_taille(5 * 1024 * 1024) == "5,0 Mo"


# ================================================================== listings
def test_parser_mlsd_ignore_cdir_pdir_et_type_les_entrees():
    lignes = [
        (".", {"type": "cdir"}),
        ("..", {"type": "pdir"}),
        ("www", {"type": "dir", "modify": "20261001103000"}),
        ("a.txt", {"type": "file", "size": "12", "modify": "20260928091500.123"}),
        ("casse.bin", {"type": "file", "size": "pasunnombre"}),
    ]
    e = parser_mlsd(lignes)
    assert [x.nom for x in e] == ["www", "a.txt", "casse.bin"]
    assert e[0].dossier and e[0].taille is None and e[0].modifie == "01/10/2026 10:30"
    assert e[1].taille == 12 and e[1].modifie == "28/09/2026 09:15"
    assert e[2].taille is None


def test_parser_liste_unix():
    lignes = [
        "total 12",
        "drwxr-xr-x   2 user group     4096 Sep 28 10:12 www",
        "-rw-r--r--   1 user group     1234 Sep 28 10:12 index.html",
        "-rw-r--r--   1 user group      999 Jan  3  2025 vieux fichier.txt",
        "lrwxrwxrwx   1 user group       11 Sep 28 10:12 lien -> www/index.html",
        "drwxr-xr-x   2 user group     4096 Sep 28 10:12 .",
        "ligne exotique qu'on ne comprend pas",
    ]
    e = parser_liste_unix(lignes)
    assert [x.nom for x in e] == ["www", "index.html", "vieux fichier.txt", "lien"]
    assert e[0].dossier and e[0].taille is None
    assert e[1].taille == 1234
    assert e[2].modifie == "Jan  3  2025"
    assert not e[3].dossier        # un lien est traité comme un fichier


def test_trier_dossiers_d_abord_insensible_a_la_casse():
    e = [Entree("b.txt", False), Entree("Zeta", True), Entree("a.txt", False), Entree("alpha", True)]
    assert [x.nom for x in trier(e)] == ["alpha", "Zeta", "a.txt", "b.txt"]


# ============================================================== connexions
def _conn(**kw):
    base = dict(id="x1", nom="OVH", protocole="ftps", hote="ftp.exemple.net", port=21,
                utilisateur="moi")
    base.update(kw)
    return Connexion(**base)


def test_connexion_valide():
    assert valider_connexion(_conn()) == []


@pytest.mark.parametrize("champ, valeur", [
    ("nom", " "), ("hote", ""), ("hote", "ftp://exemple.net"), ("hote", "moi@exemple.net"),
    ("hote", "a b"), ("port", 0), ("port", 70000), ("utilisateur", ""), ("protocole", "http"),
])
def test_connexion_invalide(champ, valeur):
    assert valider_connexion(_conn(**{champ: valeur}))


def test_nom_de_connexion_unique_sans_se_comparer_a_soi():
    autres = [_conn(id="a", nom="OVH"), _conn(id="b", nom="Autre")]
    assert valider_connexion(_conn(id="c", nom="ovh"), autres)          # doublon (casse ignorée)
    assert valider_connexion(_conn(id="a", nom="OVH"), autres) == []    # renommage de soi


def test_aller_retour_dict_et_entrees_abimees():
    c = _conn(verifier_certificat=False, dossier_initial="/www")
    assert Connexion.depuis_dict(c.vers_dict()) == c
    assert Connexion.depuis_dict("pas un dict") is None
    assert Connexion.depuis_dict({"nom": "sans id"}) is None
    abimee = Connexion.depuis_dict({"id": "z", "protocole": "bizarre", "port": "abc"})
    assert abimee.protocole == "sftp" and abimee.port == 22


def test_le_dict_ne_contient_aucun_mot_de_passe():
    assert not any("pass" in k or "mdp" in k for k in _conn().vers_dict())


def test_nouvel_id_unique():
    assert len({nouvel_id() for _ in range(50)}) == 50


# ============================================================ client factice
def test_connexion_refusee():
    with pytest.raises(ErreurFichiers):
        ClientFactice().connecter("refuse")


def test_sans_connexion_rien_ne_marche():
    with pytest.raises(ErreurFichiers):
        ClientFactice().lister("/")


def test_lister_racine_et_sous_dossier(client):
    racine = client.lister("/")
    assert [e.nom for e in racine][:2] == ["logs", "www"]        # dossiers d'abord
    assert "lisez-moi.txt" in [e.nom for e in racine]
    assert {e.nom for e in client.lister("/www")} == {"images", "index.html", "style.css"}
    with pytest.raises(ErreurFichiers):
        client.lister("/inexistant")


def test_telecharger_ecrit_le_fichier_sans_laisser_de_part(client, tmp_path):
    cible = tmp_path / "index.html"
    client.telecharger("/www/index.html", str(cible), _rien, _jamais)
    assert cible.read_bytes() == b"<h1>Bonjour</h1>\n"
    assert not (tmp_path / "index.html.part").exists()


def test_telecharger_annule_ne_laisse_rien(client, tmp_path):
    cible = tmp_path / "acces.log"
    with pytest.raises(TransfertAnnule):
        client.telecharger("/logs/acces.log", str(cible), _rien, lambda: True)
    assert not cible.exists()
    assert not (tmp_path / "acces.log.part").exists()


def test_telecharger_introuvable(client, tmp_path):
    with pytest.raises(ErreurFichiers):
        client.telecharger("/nope", str(tmp_path / "x"), _rien, _jamais)


def test_envoyer_puis_relister(client, tmp_path):
    source = tmp_path / "nouveau.txt"
    source.write_bytes(b"x" * 100_000)
    suivi = []
    client.envoyer(str(source), "/www/nouveau.txt", lambda f, t: suivi.append((f, t)), _jamais)
    assert ("nouveau.txt", 100_000) in [(e.nom, e.taille) for e in client.lister("/www")]
    assert suivi[-1] == (100_000, 100_000)


def test_envoyer_refuse_d_ecraser_sans_accord(client, tmp_path):
    source = tmp_path / "a.txt"
    source.write_bytes(b"nouveau")
    with pytest.raises(ErreurFichiers):
        client.envoyer(str(source), "/www/index.html", _rien, _jamais)
    assert dict((e.nom, e.taille) for e in client.lister("/www"))["index.html"] == 17
    client.envoyer(str(source), "/www/index.html", _rien, _jamais, remplacer=True)
    assert dict((e.nom, e.taille) for e in client.lister("/www"))["index.html"] == 7


def test_envoyer_annule_ne_cree_rien(client, tmp_path):
    source = tmp_path / "gros.bin"
    source.write_bytes(b"x" * 100_000)
    with pytest.raises(TransfertAnnule):
        client.envoyer(str(source), "/gros.bin", _rien, lambda: True)
    assert "gros.bin" not in [e.nom for e in client.lister("/")]


def test_envoyer_dans_un_dossier_inexistant(client, tmp_path):
    source = tmp_path / "a.txt"
    source.write_bytes(b"a")
    with pytest.raises(ErreurFichiers):
        client.envoyer(str(source), "/nulle/part/a.txt", _rien, _jamais)


def test_creer_dossier(client):
    client.creer_dossier("/www/nouveau")
    assert "nouveau" in [e.nom for e in client.lister("/www")]
    with pytest.raises(ErreurFichiers):
        client.creer_dossier("/www/nouveau")            # existe déjà
    with pytest.raises(ErreurFichiers):
        client.creer_dossier("/a/b/c")                  # parent absent


def test_supprimer_fichier(client):
    client.supprimer_fichier("/lisez-moi.txt")
    assert "lisez-moi.txt" not in [e.nom for e in client.lister("/")]
    with pytest.raises(ErreurFichiers):
        client.supprimer_fichier("/lisez-moi.txt")


def test_supprimer_fichier_refuse_un_dossier(client):
    with pytest.raises(ErreurFichiers):
        client.supprimer_fichier("/www")                # ce n'est pas un fichier


def test_pas_de_suppression_recursive(client):
    with pytest.raises(ErreurFichiers, match="pas vide"):
        client.supprimer_dossier_vide("/www")
    assert "index.html" in [e.nom for e in client.lister("/www")]   # rien n'a bougé
    client.creer_dossier("/vide")
    client.supprimer_dossier_vide("/vide")
    assert "vide" not in [e.nom for e in client.lister("/")]


def test_la_racine_ne_se_supprime_pas(client):
    with pytest.raises(ErreurFichiers):
        client.supprimer_dossier_vide("/")


def test_arbre_demo_non_partage_entre_clients(tmp_path):
    a, b = ClientFactice(), ClientFactice()
    a.connecter("ok")
    b.connecter("ok")
    a.supprimer_fichier("/lisez-moi.txt")
    assert "lisez-moi.txt" in [e.nom for e in b.lister("/")]


def test_la_cle_globale_existe_et_est_vide_par_defaut():
    from core.profils import GLOBAL_DEFAULTS, PROFIL_DEFAULTS
    assert GLOBAL_DEFAULTS["fichiers_connexions"] == []
    assert "fichiers_connexions" not in PROFIL_DEFAULTS


def test_cle_secret_dans_le_coffre():
    from core.fichiers_distants import cle_secret
    assert cle_secret("ab12") == "global:fichiers_mdp:ab12"


def test_cle_secret_globale_n_est_pas_prefixee_par_profil():
    from core.profils import secret_key
    assert secret_key("srv1", "global:fichiers_mdp:ab12") == "global:fichiers_mdp:ab12"
    assert secret_key("srv1", "ssh_password") == "srv:srv1:ssh_password"
