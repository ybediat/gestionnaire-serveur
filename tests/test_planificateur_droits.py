"""tests/test_planificateur_droits.py — contrôle des droits avant installation (brique 15).

Deux fonctions pures, sans Qt :
  * `build_verif_ecriture_cmd` : commande de test d'écriture (témoin créé puis supprimé) ;
  * `message_droits` : explication pédagogique + commande de correction (`ls -ld`, `chown`).
"""
from modules.planificateur import build_verif_ecriture_cmd, message_droits


# ------------------------------------------------------ build_verif_ecriture_cmd
def test_verif_ecriture_cree_et_supprime_un_temoin():
    cmd = build_verif_ecriture_cmd("/backup")
    assert cmd == (
        "mkdir -p /backup && touch /backup/.gs_test_ecriture "
        "&& rm -f /backup/.gs_test_ecriture"
    )


def test_verif_ecriture_quote_les_chemins_avec_espace():
    cmd = build_verif_ecriture_cmd("/mnt/mes sauvegardes")
    assert "'/mnt/mes sauvegardes'" in cmd
    assert cmd.startswith("mkdir -p ")


# ---------------------------------------------------------------- message_droits
def test_message_droits_contient_les_elements_pedagogiques():
    msg = message_droits("/backup", "admin", "touch: cannot touch: Permission denied")
    # cible + utilisateur
    assert "/backup" in msg
    assert "admin" in msg
    # commandes exactes expliquées
    assert "ls -ld /backup" in msg
    assert "sudo chown -R admin /backup" in msg
    # notions expliquées (pédagogie maximum)
    assert "écriture" in msg.lower() or "écrire" in msg.lower()
    assert "propriétaire" in msg.lower()
    # le vrai message d'erreur du serveur est repris
    assert "Permission denied" in msg


def test_message_droits_defauts_surs_sans_user_ni_stderr():
    msg = message_droits("/backup", "")
    assert "votre utilisateur" in msg
    assert "sudo chown -R votre utilisateur /backup" in msg
