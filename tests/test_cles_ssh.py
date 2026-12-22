"""tests/test_cles_ssh.py — clés SSH autorisées (brique 33), sans Qt.

Le test qui compte vraiment est le **round-trip** : parser puis reconstruire un
`authorized_keys` réel ne doit rien changer. S'il casse, une clé restreinte par
`from="…"` perd sa restriction en repassant par l'application — un
affaiblissement de sécurité parfaitement invisible à l'écran.

Les fixtures `authorized_keys.txt` et `ssh_keygen_lf.txt` portent de VRAIES
clés : `test_les_empreintes_locales_correspondent_a_ssh_keygen` vérifie que les
deux fichiers racontent la même chose, donc qu'aucun des deux n'a dérivé.
"""
import base64
import os
import re
import shutil
import subprocess

import pytest

from conftest import lire_fixture
from core.cles_ssh import (
    ErreurCles,
    MARQUEUR_EOF,
    RSA_MINIMUM,
    CleAutorisee,
    ajouter,
    build_ecriture_cmd,
    build_empreintes_cmd,
    build_liste_cmd,
    build_sauvegarde_cmd,
    composer_ligne,
    construire_fichier,
    controler_empreintes,
    empreinte_cle_locale,
    empreinte_session_simulee,
    empreintes_locales,
    generer_paire_ed25519,
    horodatage,
    motif_refus_revocation,
    niveau_qualite,
    parser_authorized_keys,
    parser_empreintes,
    parser_sauvegarde,
    qualite,
    retirer,
    valider_cle_publique,
)

TS = "20260725-143012"


@pytest.fixture(scope="module")
def contenu():
    return lire_fixture("authorized_keys.txt")


@pytest.fixture(scope="module")
def cles(contenu):
    return parser_authorized_keys(contenu)


def _blob(*champs: bytes) -> str:
    """Fabrique un blob SSH (chaînes préfixées de leur longueur) en base64."""
    corps = b"".join(len(c).to_bytes(4, "big") + c for c in champs)
    return base64.b64encode(corps).decode("ascii")


# DSA synthétique : seuls le type annoncé et la taille de `p` (1024 bits) comptent
# pour `qualite`. Générer une vraie clé DSA n'apporterait rien de plus au test.
_BLOB_DSA = _blob(
    b"ssh-dss", b"\x00" + b"\xff" * 128, b"\x01", b"\x02", b"\x03"
)
LIGNE_DSA = f"ssh-dss {_BLOB_DSA} legacy@vieux-nas"

# Ed25519 structurellement valide (blob complet, partie publique de 32 octets).
# Une clé bricolée à la main serait refusée comme tronquée — c'est le but.
_BLOB_ED25519 = _blob(b"ssh-ed25519", bytes(range(32)))


# ============================================================================
#                                  PARSING
# ============================================================================
def test_parsing_des_trois_cles(cles):
    assert [cle.type_cle for cle in cles] == ["ssh-ed25519", "ssh-rsa", "ssh-rsa"]
    assert [cle.commentaire for cle in cles] == [
        "yannis@pc-bureau", "yannis@portable", "sauvegarde@nas"
    ]
    assert [cle.taille for cle in cles] == [256, 4096, 2048]
    assert all(cle.empreinte.startswith("SHA256:") for cle in cles)


def test_les_options_sont_conservees(cles):
    restreinte = cles[2]
    assert restreinte.options.startswith('from="192.168.1.0/24,10.0.0.5"')
    assert "no-agent-forwarding" in restreinte.options
    # Les deux autres n'en ont pas : une option ne s'invente pas non plus.
    assert cles[0].options == "" and cles[1].options == ""


def test_lignes_vides_et_commentaires_ignores(contenu, cles):
    assert "#" in contenu and "\n\n" in contenu   # la fixture en contient bien
    assert len(cles) == 3
    assert not any(cle.ligne.startswith("#") for cle in cles)


def test_ligne_inconnue_preservee_telle_quelle():
    brute = "cette-ligne-nest-pas-une-cle AAAA?? bidule"
    cles = parser_authorized_keys(f"{brute}\n")
    assert len(cles) == 1
    assert cles[0].ligne == brute
    assert cles[0].type_cle == "" and cles[0].reconnue is False
    # Et elle ressort intacte du fichier reconstruit : on ne perd jamais rien.
    assert construire_fichier(cles) == brute + "\n"


def test_commentaire_avec_espaces():
    cle = parser_authorized_keys(f"ssh-ed25519 {_BLOB_ED25519} portable de Yannis")[0]
    assert cle.commentaire == "portable de Yannis"


def test_option_command_avec_espaces():
    ligne = f'command="/usr/bin/backup --now",no-pty ssh-ed25519 {_BLOB_ED25519} sauvegarde'
    cle = parser_authorized_keys(ligne)[0]
    assert cle.options == 'command="/usr/bin/backup --now",no-pty'
    assert cle.type_cle == "ssh-ed25519"
    assert cle.commentaire == "sauvegarde"


# ============================================================================
#                              ROUND-TRIP
# ============================================================================
def test_round_trip_ne_modifie_rien(contenu, cles):
    """Parser puis reconstruire un fichier réel : aucune ligne de clé ne bouge."""
    attendu = [
        ligne.strip() for ligne in contenu.splitlines()
        if ligne.strip() and not ligne.strip().startswith("#")
    ]
    assert construire_fichier(cles) == "\n".join(attendu) + "\n"


def test_round_trip_idempotent(cles):
    assert parser_authorized_keys(construire_fichier(cles)) == cles


def test_les_options_survivent_a_un_ajout_puis_une_revocation(cles):
    """Le scénario complet de la brique : une clé `from=` traverse deux gestes."""
    restreinte = cles[2]
    nouvelle = f"ssh-ed25519 {_BLOB_ED25519} pc-portable"
    apres_ajout = ajouter(cles, nouvelle)
    apres_retrait = retirer(apres_ajout, cles[1].empreinte)
    final = parser_authorized_keys(construire_fichier(apres_retrait))
    survivante = next(cle for cle in final if cle.empreinte == restreinte.empreinte)
    assert survivante.ligne == restreinte.ligne
    assert survivante.options == restreinte.options


# ============================================================================
#                        VALIDATION D'UNE SAISIE
# ============================================================================
def test_cle_valide_acceptee(cles):
    assert valider_cle_publique(cles[0].ligne) is None
    assert valider_cle_publique(cles[2].ligne) is None


def test_cle_privee_collee_message_dedie():
    privee = (
        "-----BEGIN OPENSSH PRIVATE KEY-----\n"
        "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gt\n"
        "-----END OPENSSH PRIVATE KEY-----\n"
    )
    message = valider_cle_publique(privee)
    assert message is not None
    assert "PRIVÉE" in message
    assert "jamais quitter ce PC" in message
    # Et le geste d'ajout refuse, donc rien ne peut partir au serveur.
    with pytest.raises(ErreurCles):
        ajouter([], privee)


def test_cle_tronquee_refusee(cles):
    tronquee = cles[0].ligne[: len(cles[0].ligne) // 2]
    assert valider_cle_publique(tronquee) is not None


def test_type_inconnu_refuse():
    message = valider_cle_publique("ssh-magique AAAAB3NzaC1yc2E= bidule@nulle-part")
    assert message is not None and "Format non reconnu" in message


def test_ligne_vide_refusee():
    assert valider_cle_publique("") is not None
    assert valider_cle_publique("   \n  ") is not None


def test_cle_incoherente_refusee():
    """Type annoncé ≠ type contenu dans le blob : recopie partielle typique."""
    ligne = f"ssh-rsa {_blob(b'ssh-ed25519', b'x' * 32)} bidule"
    message = valider_cle_publique(ligne)
    assert message is not None and "incohérente" in message


def test_composer_ligne_exige_un_commentaire(cles):
    with pytest.raises(ErreurCles):
        composer_ligne(cles[0].ligne, "   ")


def test_composer_ligne_preserve_les_options(cles):
    recomposee = composer_ligne(cles[2].ligne, "NAS de sauvegarde")
    cle = parser_authorized_keys(recomposee)[0]
    assert cle.options == cles[2].options
    assert cle.empreinte == cles[2].empreinte
    assert cle.commentaire == "NAS de sauvegarde"


# ============================================================================
#                         AJOUT / RETRAIT ET GARDES
# ============================================================================
def test_ajout_dun_doublon_refuse(cles):
    with pytest.raises(ErreurCles) as erreur:
        ajouter(cles, cles[1].ligne)
    assert "déjà autorisée" in str(erreur.value)


def test_retrait_dune_empreinte_inexistante(cles):
    with pytest.raises(ErreurCles) as erreur:
        retirer(cles, "SHA256:jamaisvueailleurs")
    assert "Aucune clé" in str(erreur.value)


def test_retrait_de_la_derniere_cle_refuse(cles):
    seule = [cles[0]]
    with pytest.raises(ErreurCles) as erreur:
        retirer(seule, cles[0].empreinte)
    assert "dernière clé" in str(erreur.value)
    assert motif_refus_revocation(seule, cles[0]) is not None


def test_retrait_de_la_cle_de_session_refuse(cles):
    session = cles[0].empreinte
    with pytest.raises(ErreurCles) as erreur:
        retirer(cles, session, empreinte_session=session)
    assert "en ce moment" in str(erreur.value)
    # Et le motif est connu AVANT le clic (bouton grisé + raison affichée).
    assert motif_refus_revocation(cles, cles[0], session) is not None
    assert motif_refus_revocation(cles, cles[1], session) is None


def test_retrait_nominal(cles):
    reste = retirer(cles, cles[1].empreinte, empreinte_session=cles[0].empreinte)
    assert [cle.empreinte for cle in reste] == [cles[0].empreinte, cles[2].empreinte]


def test_sans_cle_de_session_la_garde_1_ne_bloque_rien(cles):
    """Profil connecté par mot de passe : aucune clé n'est « celle de la session »."""
    assert motif_refus_revocation(cles, cles[0], "") is None
    assert len(retirer(cles, cles[0].empreinte, empreinte_session="")) == 2


def test_ligne_illisible_non_revocable():
    inconnue = parser_authorized_keys("truc-bizarre\n")[0]
    assert motif_refus_revocation([inconnue, inconnue], inconnue) is not None


# ============================================================================
#                                QUALITÉ
# ============================================================================
def test_qualite_des_trois_cles(cles):
    assert qualite(cles[0]) == "Ed25519 — recommandée"
    assert qualite(cles[1]) == "RSA 4096 — correcte"
    assert "trop courte" in qualite(cles[2])
    assert [niveau_qualite(cle) for cle in cles] == ["recommande", "correct", "faible"]
    assert cles[2].taille < RSA_MINIMUM


def test_qualite_dsa_obsolete():
    cle = parser_authorized_keys(LIGNE_DSA)[0]
    assert cle.type_cle == "ssh-dss" and cle.taille == 1024
    assert qualite(cle) == "DSA — obsolète, à retirer"
    assert niveau_qualite(cle) == "obsolete"


def test_qualite_type_inconnu():
    inconnue = CleAutorisee(ligne="bidule", type_cle="", empreinte="", commentaire="")
    assert "non reconnu" in qualite(inconnue)
    assert niveau_qualite(inconnue) == "inconnu"


# ============================================================================
#              CONTRÔLE CROISÉ AVEC LE ssh-keygen DU SERVEUR
# ============================================================================
def test_les_empreintes_locales_correspondent_a_ssh_keygen(cles):
    """Les deux fixtures doivent raconter la même chose — sinon l'une a dérivé."""
    serveur = parser_empreintes(lire_fixture("ssh_keygen_lf.txt"))
    assert [(bits, emp, com) for bits, emp, com, _ in serveur] == [
        (cle.taille, cle.empreinte, cle.commentaire) for cle in cles
    ]


def test_aucune_anomalie_sur_les_fixtures(cles):
    assert controler_empreintes(cles, lire_fixture("ssh_keygen_lf.txt")) == []


def test_anomalie_si_le_serveur_ignore_une_cle(cles):
    partiel = "\n".join(lire_fixture("ssh_keygen_lf.txt").splitlines()[:2])
    anomalies = controler_empreintes(cles, partiel)
    assert len(anomalies) == 1 and "sauvegarde@nas" in anomalies[0]


def test_sortie_vide_ne_fabrique_aucune_alerte(cles):
    assert controler_empreintes(cles, "") == []


# ============================================================================
#                       CLÉ DE SESSION ET GÉNÉRATION LOCALE
# ============================================================================
def test_empreinte_de_session_simulee(contenu, cles):
    assert empreinte_session_simulee(contenu) == cles[0].empreinte


def test_empreinte_de_session_simulee_absente():
    assert empreinte_session_simulee("ssh-rsa AAAA bidule\n") == ""


def test_empreinte_cle_locale_sans_chemin():
    assert empreinte_cle_locale("") == ""
    assert empreinte_cle_locale("/chemin/qui/n/existe/pas") == ""


# --------------------------------------------- empreintes_locales (brique 66)
def test_empreintes_locales_sur_une_paire_reelle(tmp_path):
    a = str(tmp_path / "id_a")
    b = str(tmp_path / "id_b")
    _, ligne_a = generer_paire_ed25519(a, "clé A")
    generer_paire_ed25519(b, "clé B")
    emp_a = parser_authorized_keys(ligne_a)[0].empreinte

    trouvees = empreintes_locales([a, "", b, "/n/existe/pas", a])
    assert len(trouvees) == 2               # doublon et chemins morts ignorés
    assert trouvees[emp_a] == a             # {empreinte: chemin}


def test_empreintes_locales_liste_vide_ou_sans_cle():
    assert empreintes_locales([]) == {}
    assert empreintes_locales(["", None, "/rien"]) == {}


def test_generation_locale_puis_relecture(tmp_path):
    chemin = str(tmp_path / "id_test")
    prive, ligne = generer_paire_ed25519(chemin, "PC de test")
    assert os.path.isfile(prive) and os.path.isfile(prive + ".pub")
    assert valider_cle_publique(ligne) is None
    cle = parser_authorized_keys(ligne)[0]
    assert cle.type_cle == "ssh-ed25519" and cle.commentaire == "PC de test"
    # La clé de session se retrouve bien à partir du chemin de la privée.
    assert empreinte_cle_locale(prive) == cle.empreinte


def test_generation_nesecrase_jamais_une_cle_existante(tmp_path):
    chemin = str(tmp_path / "id_test")
    generer_paire_ed25519(chemin, "PC de test")
    with pytest.raises(ErreurCles):
        generer_paire_ed25519(chemin, "PC de test")
    # Sauf demande explicite (parcours d'installation), qui relit l'existante.
    _, ligne = generer_paire_ed25519(chemin, "autre nom", reutiliser=True)
    assert "PC de test" in ligne


@pytest.mark.skipif(os.name != "nt", reason="ACL propres à Windows")
def test_generation_windows_est_acceptee_par_openssh(tmp_path):
    """Le vrai lecteur à satisfaire est OpenSSH, pas `os.stat`."""
    ssh_keygen = shutil.which("ssh-keygen")
    if not ssh_keygen:
        pytest.skip("ssh-keygen absent")
    privee, _ligne = generer_paire_ed25519(str(tmp_path / "pgtunnel"), "pgtunnel")
    resultat = subprocess.run(
        [ssh_keygen, "-y", "-f", privee],
        capture_output=True,
        text=True,
        check=False,
    )
    assert resultat.returncode == 0, resultat.stderr
    assert "UNPROTECTED PRIVATE KEY FILE" not in resultat.stderr


# ============================================================================
#                            COMMANDES SERVEUR
# ============================================================================
def _toutes_les_commandes(contenu_fichier: str) -> list[str]:
    return [
        build_liste_cmd(),
        build_empreintes_cmd(),
        build_sauvegarde_cmd(TS),
        build_ecriture_cmd(contenu_fichier, TS),
    ]


def test_aucune_commande_interdite_ni_sshd_config(contenu):
    for commande in _toutes_les_commandes(construire_fichier(parser_authorized_keys(contenu))):
        assert "rm -r" not in commande
        assert "sshd_config" not in commande
        assert "ssh-copy-id" not in commande


def test_ecriture_atomique_par_temporaire_et_mv(contenu):
    commande = build_ecriture_cmd(construire_fichier(parser_authorized_keys(contenu)), TS)
    assert 'mv "$T" "$F"' in commande
    assert 'cat > "$T"' in commande
    # Jamais de redirection vers le fichier final : ce serait une troncature.
    assert '> "$F"' not in commande
    assert f"authorized_keys.bak-{TS}" not in commande  # la sauvegarde est un geste à part


def test_sauvegarde_horodatee(contenu):
    commande = build_sauvegarde_cmd(TS)
    assert f'B="$HOME/.ssh/authorized_keys.bak-{TS}"' in commande
    assert 'cp -p "$F" "$B"' in commande
    assert parser_sauvegarde(lire_fixture("cp_backup.txt")).endswith(".bak-20260725-143012")
    assert parser_sauvegarde("ABSENT|/home/yannis/.ssh/authorized_keys") == ""


def test_ecriture_refuse_un_contenu_vide():
    for vide in ("", "   ", "\n\n"):
        with pytest.raises(ErreurCles) as erreur:
            build_ecriture_cmd(vide, TS)
        assert "aucun accès" in str(erreur.value)


def test_ecriture_refuse_le_marqueur_de_fin():
    with pytest.raises(ErreurCles):
        build_ecriture_cmd(f"ssh-rsa AAAA {MARQUEUR_EOF} bidule\n", TS)


def test_horodatage_triable():
    assert re.fullmatch(r"\d{8}-\d{6}", horodatage())


# ============================================================================
#          NON-RÉGRESSION DU MODE --fake : chaque commande a SA fixture
# ============================================================================
def _resoudre(cmd: str):
    """Reproduit la résolution de FakeSshService : première regex qui matche."""
    from core.fake_fixtures import FIXTURES

    for motif, spec, code in FIXTURES:
        if re.search(motif, cmd):
            return spec, code
    return None, 127


def test_les_commandes_tombent_sur_leur_fixture(contenu):
    """Verrouille l'ordre de la table : aucune regex antérieure ne les capte.

    C'est ce qui interdit de revenir à `mkdir -p` ou `echo` dans les scripts
    (captés respectivement par les briques 04 et 00, bien plus haut).
    """
    fichier = construire_fichier(parser_authorized_keys(contenu))
    attendus = {
        build_liste_cmd(): "fichier:authorized_keys.txt",
        build_empreintes_cmd(): "fichier:ssh_keygen_lf.txt",
        build_sauvegarde_cmd(TS): "fichier:cp_backup.txt",
        build_ecriture_cmd(fichier, TS): "fichier:mv_atomique.txt",
    }
    for commande, attendu in attendus.items():
        spec, code = _resoudre(commande)
        assert spec == attendu, f"mauvaise fixture pour : {commande.splitlines()[0]}"
        assert code == 0


# ============================================================================
#   REVUE SÉCURITÉ DU 10/11/2026 : IDENTIFIER LA CLÉ DE CE PC
# ============================================================================
def test_motif_cle_publique_ignore_options_et_commentaire():
    from core.cles_ssh import motif_cle_publique

    ligne = 'restrict,from="10.0.0.1" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc gestionnaire-serveur'
    assert motif_cle_publique(ligne) == "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc"
    assert motif_cle_publique("pas une clé") == ""
    assert motif_cle_publique("") == ""


def test_lire_publique_existante_ne_cree_jamais_rien(tmp_path):
    from core.cles_ssh import generer_paire_ed25519, lire_publique_existante

    absente = tmp_path / "id_absente"
    assert lire_publique_existante(str(absente)) == ""
    assert not absente.exists() and not (tmp_path / "id_absente.pub").exists()

    prive, ligne = generer_paire_ed25519(str(tmp_path / "id_test"), "gestionnaire-serveur")
    assert lire_publique_existante(prive) == ligne
    # `.pub` perdu : reconstruit en mémoire depuis la privée, sans réécrire le fichier.
    (tmp_path / "id_test.pub").unlink()
    reconstruite = lire_publique_existante(prive)
    assert reconstruite.split()[:2] == ligne.split()[:2]
    assert not (tmp_path / "id_test.pub").exists()
