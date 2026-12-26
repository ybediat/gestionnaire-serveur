"""tests/test_cles_cibles.py — clés par cible (brique 63), sans Qt.

La brique 33 avait un seul fichier : `~/.ssh/authorized_keys`. La 63 en ajoute
deux — le tunnel PostgreSQL et le déverrouillage distant — sans toucher au
moteur, seulement en rendant les GARDES conscientes de la cible. Ce sont ces
gardes, et les deux spécificités d'écriture, que ce fichier verrouille :

* la dernière clé du compte SSH reste irrévocable, celle du tunnel ne l'est
  plus (c'est le geste normal du jour où plus personne ne doit joindre la base) ;
* l'écriture de la cible tunnel rend le fichier à `pgtunnel` (`sshd` refuserait
  une clé appartenant à root, StrictModes) ;
* celle de la cible dropbear est suivie d'`update-initramfs -u`, sans quoi la
  clé révoquée resterait active au prochain démarrage.

Aucun Qt ici (convention du projet) : tout est de la donnée et des chaînes.
"""
from __future__ import annotations

import re

import pytest

from core.cles_ssh import (
    CIBLE_COMPTE,
    CIBLE_DROPBEAR,
    CIBLE_TUNNEL,
    CIBLES,
    COMPTE_TUNNEL_PG,
    ErreurCles,
    build_ecriture_cmd,
    cible_par_id,
    commande_apres_ecriture,
    commande_ecriture,
    commande_empreintes,
    commande_liste,
    commande_sauvegarde,
    composer_ligne_pour_cible,
    construire_fichier,
    motif_refus_revocation,
    parser_authorized_keys,
    retirer,
)

TS = "20260830-120000"


def _cles(*commentaires: str):
    """Fabrique n clés valides et distinctes, sans dépendre d'une fixture."""
    import base64
    import hashlib
    import struct

    lignes = []
    for commentaire in commentaires:
        brut = hashlib.sha256(commentaire.encode()).digest()
        type_cle = b"ssh-ed25519"
        blob = (
            struct.pack(">I", len(type_cle)) + type_cle
            + struct.pack(">I", 32) + brut
        )
        lignes.append(
            f"ssh-ed25519 {base64.b64encode(blob).decode()} {commentaire}"
        )
    return parser_authorized_keys("\n".join(lignes))


# ---------------------------------------------------------------- les cibles
def test_les_trois_cibles_pointent_des_fichiers_distincts():
    fichiers = [cible.fichier for cible in CIBLES]
    assert len(set(fichiers)) == 3
    assert CIBLE_COMPTE.fichier.startswith("$HOME/")
    assert CIBLE_TUNNEL.fichier == f"/home/{COMPTE_TUNNEL_PG}/.ssh/authorized_keys"
    assert CIBLE_DROPBEAR.fichier == "/etc/dropbear/initramfs/authorized_keys"


def test_le_drapeau_sudo_suit_la_position_du_fichier():
    """Hors `$HOME` = root. Le compte de connexion, lui, n'a rien à demander."""
    assert CIBLE_COMPTE.sudo is False
    assert CIBLE_TUNNEL.sudo is True
    assert CIBLE_DROPBEAR.sudo is True
    for cible in CIBLES:
        assert cible.sudo == (not cible.fichier.startswith("$HOME"))


def test_seul_le_compte_de_connexion_interdit_le_fichier_vide():
    assert CIBLE_COMPTE.permettre_vide is False
    assert CIBLE_TUNNEL.permettre_vide is True
    assert CIBLE_DROPBEAR.permettre_vide is True


def test_seul_le_compte_de_connexion_porte_la_cle_de_session():
    """`empreinte_session` n'a de sens que là : vérifié, pas supposé."""
    assert CIBLE_COMPTE.compte_de_session is True
    assert CIBLE_TUNNEL.compte_de_session is False
    assert CIBLE_DROPBEAR.compte_de_session is False


def test_cible_par_id_retombe_sur_le_compte_ssh():
    assert cible_par_id("tunnel") is CIBLE_TUNNEL
    assert cible_par_id("") is CIBLE_COMPTE
    assert cible_par_id("inconnue") is CIBLE_COMPTE


def test_le_chemin_du_tunnel_ne_diverge_pas_du_parcours():
    """`core/` duplique le compte plutôt que d'importer le contenu pédagogique.

    C'est la règle du projet (core ne dépend pas de `parcours/`) ; le prix à
    payer est ce test, qui hurle si l'un des deux bouge sans l'autre.
    """
    from parcours.postgresql import COMPTE_TUNNEL

    assert COMPTE_TUNNEL_PG == COMPTE_TUNNEL


def test_installation_reutilise_la_constante_commune():
    from modules.installation import CIBLE_CLE_TUNNEL
    from parcours.postgresql import OPTIONS_CLE_TUNNEL
    from core.cles_ssh import OPTIONS_CLE_TUNNEL as OPTIONS_CLE_TUNNEL_CORE

    assert CIBLE_CLE_TUNNEL == CIBLE_TUNNEL.fichier
    assert OPTIONS_CLE_TUNNEL == OPTIONS_CLE_TUNNEL_CORE


def test_ajout_d_une_cle_tunnel_applique_toujours_la_restriction():
    ligne = _cles("poste@metier")[0].ligne
    restreinte = composer_ligne_pour_cible(ligne, "poste métier", CIBLE_TUNNEL)

    assert restreinte.startswith(
        'restrict,port-forwarding,permitopen="127.0.0.1:5432" ssh-ed25519 '
    )
    assert restreinte.endswith(" poste métier")


def test_ajout_d_une_cle_hors_tunnel_conserve_ses_options():
    ligne = 'no-port-forwarding ' + _cles("poste@metier")[0].ligne
    assert composer_ligne_pour_cible(ligne, "poste métier", CIBLE_COMPTE).startswith(
        "no-port-forwarding ssh-ed25519 "
    )


# ----------------------------------------------------------------- les gardes
def test_derniere_cle_du_compte_ssh_refusee_avec_son_motif():
    cles = _cles("seule@pc")
    motif = motif_refus_revocation(cles, cles[0], "", CIBLE_COMPTE.permettre_vide)
    assert motif is not None and "dernière clé" in motif
    with pytest.raises(ErreurCles):
        retirer(cles, cles[0].empreinte, "", CIBLE_COMPTE.permettre_vide)


@pytest.mark.parametrize("cible", [CIBLE_TUNNEL, CIBLE_DROPBEAR])
def test_derniere_cle_des_autres_cibles_autorisee(cible):
    cles = _cles("seule@poste")
    assert motif_refus_revocation(cles, cles[0], "", cible.permettre_vide) is None
    assert retirer(cles, cles[0].empreinte, "", cible.permettre_vide) == []


def test_la_garde_de_session_reste_active_sur_toutes_les_cibles():
    """`permettre_vide` ne lève QUE la garde « dernière clé »."""
    cles = _cles("a@pc", "b@pc")
    motif = motif_refus_revocation(
        cles, cles[0], cles[0].empreinte, CIBLE_TUNNEL.permettre_vide
    )
    assert motif is not None and "en ce moment" in motif


def test_defauts_inchanges_pour_la_brique_33():
    """Sans le nouveau paramètre, tout se comporte exactement comme avant."""
    cles = _cles("seule@pc")
    assert motif_refus_revocation(cles, cles[0]) is not None
    with pytest.raises(ErreurCles):
        retirer(cles, cles[0].empreinte)
    with pytest.raises(ErreurCles):
        build_ecriture_cmd("", TS)


# -------------------------------------------------------------- les écritures
def test_ecriture_vide_refusee_sur_le_compte_ssh_acceptee_ailleurs():
    with pytest.raises(ErreurCles):
        commande_ecriture("", TS, CIBLE_COMPTE)
    for cible in (CIBLE_TUNNEL, CIBLE_DROPBEAR):
        commande = commande_ecriture("", TS, cible)
        assert cible.fichier in commande
        # La garde shell doublait la garde Python : elle doit tomber aussi,
        # sinon le script refuserait ce que l'appli vient d'autoriser.
        assert "contenu vide, ecriture annulee" not in commande


def test_la_garde_shell_reste_sur_le_compte_ssh():
    commande = commande_ecriture(construire_fichier(_cles("a@pc")), TS, CIBLE_COMPTE)
    assert "contenu vide, ecriture annulee" in commande


def test_l_ecriture_du_tunnel_rend_le_fichier_a_son_proprietaire():
    """Sans `chown`, le fichier reste à root après le `mv` : sshd refuse la clé."""
    commande = commande_ecriture(construire_fichier(_cles("a@poste")), TS, CIBLE_TUNNEL)
    assert f"chown {COMPTE_TUNNEL_PG}:{COMPTE_TUNNEL_PG}" in commande
    assert re.search(r'chmod 600 "\$F"', commande)
    # Un seul `sudo`, en tête : jamais un `sudo` par ligne (CLAUDE.md).
    assert commande.startswith("sudo sh -c ")
    assert commande.count("sudo ") == 1


def test_seule_la_cible_dropbear_reconstruit_l_initramfs():
    assert commande_apres_ecriture(CIBLE_DROPBEAR) == "sudo update-initramfs -u"
    assert commande_apres_ecriture(CIBLE_COMPTE) == ""
    assert commande_apres_ecriture(CIBLE_TUNNEL) == ""


def test_l_initramfs_est_une_commande_separee_pas_une_ligne_du_script():
    """Elle peut échouer alors que le fichier, lui, est bien écrit.

    Mélangée au script d'écriture, son échec ferait dire « le fichier n'a PAS
    été modifié » — un mensonge, et le pire des messages ici.
    """
    commande = commande_ecriture(
        construire_fichier(_cles("a@pc")), TS, CIBLE_DROPBEAR
    )
    assert "update-initramfs" not in commande


def test_lecture_et_sauvegarde_portent_le_sudo_de_la_cible():
    for cible in CIBLES:
        for commande in (
            commande_liste(cible),
            commande_empreintes(cible),
            commande_sauvegarde(TS, cible),
        ):
            assert commande.startswith("sudo ") == cible.sudo
            assert cible.fichier in commande


# ------------------------------------------------------------------ mode fake
def _resoudre(cmd: str):
    """Reproduit la résolution de FakeSshService : première regex qui matche."""
    from core.fake_fixtures import FIXTURES

    for motif, spec, code in FIXTURES:
        if re.search(motif, cmd):
            return spec, code
    return None, 127


@pytest.mark.parametrize(
    "cible, liste, empreintes",
    [
        (CIBLE_COMPTE, "fichier:authorized_keys.txt", "fichier:ssh_keygen_lf.txt"),
        (CIBLE_TUNNEL, "fichier:authorized_keys_tunnel.txt",
         "fichier:ssh_keygen_lf_tunnel.txt"),
        (CIBLE_DROPBEAR, "fichier:authorized_keys_dropbear.txt",
         "fichier:ssh_keygen_lf_dropbear.txt"),
    ],
)
def test_chaque_cible_tombe_sur_SA_fixture(cible, liste, empreintes):
    """Trois cibles, trois listes : sinon le sélecteur ferait une démo qui ment.

    Le piège attrapé ici : la fixture du dépôt de clé du parcours 19 portait le
    même chemin que la cible tunnel, bien plus haut dans la table — elle rendait
    une liste VIDE avec un code 0, ce qui est pire qu'un 127.
    """
    for commande, attendu in (
        (commande_liste(cible), liste),
        (commande_empreintes(cible), empreintes),
    ):
        spec, code = _resoudre(commande)
        assert spec == attendu, f"mauvaise fixture pour : {commande}"
        assert code == 0


@pytest.mark.parametrize("cible", list(CIBLES))
def test_les_ecritures_de_chaque_cible_ont_une_reponse(cible):
    contenu = construire_fichier(_cles("a@pc", "b@pc"))
    for commande in (
        commande_sauvegarde(TS, cible),
        commande_ecriture(contenu, TS, cible),
    ):
        _, code = _resoudre(commande)
        assert code == 0, f"aucune fixture pour : {commande[:60]}"
    suite = commande_apres_ecriture(cible)
    if suite:
        _, code = _resoudre(suite)
        assert code == 0


def test_les_fixtures_par_cible_sont_coherentes_avec_leurs_empreintes():
    """Le contrôle croisé `ssh-keygen -lf` ne doit signaler AUCUNE anomalie.

    Une fixture d'empreintes qui dérive de son `authorized_keys` ferait crier la
    page à l'anomalie en simulation — et masquerait un vrai signalement.
    """
    import io
    import os

    from core.cles_ssh import controler_empreintes

    racine = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")
    paires = (
        ("authorized_keys.txt", "ssh_keygen_lf.txt"),
        ("authorized_keys_tunnel.txt", "ssh_keygen_lf_tunnel.txt"),
        ("authorized_keys_dropbear.txt", "ssh_keygen_lf_dropbear.txt"),
    )
    for nom_cles, nom_empreintes in paires:
        with io.open(os.path.join(racine, nom_cles), encoding="utf-8") as flux:
            cles = parser_authorized_keys(flux.read())
        with io.open(os.path.join(racine, nom_empreintes), encoding="utf-8") as flux:
            sortie = flux.read()
        assert cles, nom_cles
        assert controler_empreintes(cles, sortie) == [], nom_cles
