"""tests/test_hosts_local.py — logique pure du fichier hosts (core/hosts_local).

On teste la fusion/retrait du bloc géré, la validation, et l'écriture atomique
sur un fichier TEMPORAIRE — jamais le vrai hosts (les fonctions prennent le
chemin en paramètre exprès).
"""
from __future__ import annotations

import core.hosts_local as h


# --------------------------------------------------------------- validation
def test_valider_ip():
    assert h.valider_ip("192.168.1.94")
    assert h.valider_ip("10.0.0.1")
    assert not h.valider_ip("999.1.1.1")
    assert not h.valider_ip("pas-une-ip")
    assert not h.valider_ip("")


def test_ip_privee_vraie_pour_le_lan():
    assert h.ip_privee("192.168.1.94")
    assert h.ip_privee("10.1.2.3")
    assert h.ip_privee("172.16.0.5")


def test_ip_privee_fausse_pour_publique_boucle_ou_nom():
    assert not h.ip_privee("8.8.8.8")            # publique
    assert not h.ip_privee("127.0.0.1")          # boucle locale
    assert not h.ip_privee("mondomaine.fr")      # nom, pas une IP


def test_valider_nom_hote():
    assert h.valider_nom_hote("nextcloud.mondomaine.fr")
    assert h.valider_nom_hote("npm.local")
    assert h.valider_nom_hote("serveur.mondomaine.fr.")  # point final toléré
    assert not h.valider_nom_hote("")
    assert not h.valider_nom_hote("-mauvais.fr")         # tiret en tête
    assert not h.valider_nom_hote("espace interdit.fr")


# --------------------------------------------------------------- rendu / lecture
def test_rendre_bloc_vide():
    assert h.rendre_bloc([]) == ""


def test_rendre_puis_extraire_round_trip():
    entrees = [("192.168.1.94", "nextcloud.mondomaine.fr"),
               ("192.168.1.94", "npm.mondomaine.fr")]
    texte = h.rendre_bloc(entrees)
    assert h.MARQUEUR_DEBUT in texte and h.MARQUEUR_FIN in texte
    assert h.extraire_entrees(texte) == entrees


def test_extraire_plusieurs_noms_sur_une_ligne():
    texte = "\n".join([h.MARQUEUR_DEBUT,
                        "192.168.1.94\tnextcloud.fr npm.fr",
                        h.MARQUEUR_FIN])
    assert h.extraire_entrees(texte) == [
        ("192.168.1.94", "nextcloud.fr"),
        ("192.168.1.94", "npm.fr"),
    ]


def test_extraire_sans_bloc_rend_vide():
    assert h.extraire_entrees("127.0.0.1 localhost\n") == []


# ------------------------------------------------------------------- fusion
SYSTEME = "127.0.0.1\tlocalhost\n::1\tlocalhost\n"


def test_fusionner_insere_sans_toucher_au_systeme():
    entrees = [("192.168.1.94", "nc.fr")]
    resultat = h.fusionner(SYSTEME, entrees)
    assert "127.0.0.1\tlocalhost" in resultat        # système préservé
    assert h.extraire_entrees(resultat) == entrees


def test_fusionner_est_idempotent():
    entrees = [("192.168.1.94", "nc.fr")]
    une_fois = h.fusionner(SYSTEME, entrees)
    deux_fois = h.fusionner(une_fois, entrees)
    assert une_fois == deux_fois


def test_fusionner_remplace_le_bloc_existant():
    ancien = h.fusionner(SYSTEME, [("192.168.1.94", "vieux.fr")])
    neuf = h.fusionner(ancien, [("192.168.1.50", "neuf.fr")])
    assert h.extraire_entrees(neuf) == [("192.168.1.50", "neuf.fr")]
    assert "vieux.fr" not in neuf
    # Un seul bloc géré, pas deux empilés.
    assert neuf.count(h.MARQUEUR_DEBUT) == 1


def test_fusionner_liste_vide_retire_le_bloc_et_garde_le_systeme():
    avec = h.fusionner(SYSTEME, [("192.168.1.94", "nc.fr")])
    sans = h.retirer_bloc(avec)
    assert h.MARQUEUR_DEBUT not in sans
    assert "127.0.0.1\tlocalhost" in sans


# --------------------------------------------------------------- écriture disque
def test_ecrire_est_atomique_et_fait_une_copie(tmp_path):
    cible = tmp_path / "hosts"
    cible.write_text(SYSTEME, encoding="utf-8")

    h.appliquer(str(cible), [("192.168.1.94", "nc.fr")])

    contenu = cible.read_text(encoding="utf-8")
    assert h.extraire_entrees(contenu) == [("192.168.1.94", "nc.fr")]
    assert "127.0.0.1\tlocalhost" in contenu
    # Copie de sûreté = contenu AVANT écriture.
    sauvegarde = tmp_path / "hosts.bak"
    assert sauvegarde.exists()
    assert sauvegarde.read_text(encoding="utf-8") == SYSTEME


def test_peut_ecrire_sur_fichier_temporaire(tmp_path):
    cible = tmp_path / "hosts"
    cible.write_text(SYSTEME, encoding="utf-8")
    assert h.peut_ecrire(str(cible)) is True


def test_peut_ecrire_faux_si_absent(tmp_path):
    assert h.peut_ecrire(str(tmp_path / "absent")) is False


def test_lire_fichier_absent_rend_vide(tmp_path):
    assert h.lire(str(tmp_path / "absent")) == ""
