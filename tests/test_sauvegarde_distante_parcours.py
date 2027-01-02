"""Tests de données du parcours « Sauvegarde vers un second serveur » (brique 59).

Garde-fous génériques (un seul `sudo`, aucune commande interdite, complétude
fake, liens `lexique:` valides) déjà couverts par `tests/test_parcours.py`
(paramétré sur `charger_tous_les_parcours()`). Ici : structure propre au
parcours — étapes attendues, cibles, chaîne de `requiert`, idempotence de
`cle_locale` via le fake à état.
"""
from __future__ import annotations

from core.parcours import charger_parcours
from core.parcours_fake import FakeParcoursSsh

_charge = charger_parcours("sauvegarde_distante")
assert _charge is not None, "le parcours sauvegarde_distante doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}


def test_les_huit_etapes_attendues():
    assert [e.etape_id for e in PARCOURS.etapes] == [
        "cle_locale",
        "choisir_dossier",
        "retention_distante",
        "stockage_disque",
        "choisir_adresse",
        "compte_distant",
        "verifier_liaison",
        "activer_bascule",
    ]


def test_cibles():
    assert _ETAPES["cle_locale"].cible == "primaire"
    assert _ETAPES["choisir_dossier"].cible == "distant"
    assert _ETAPES["retention_distante"].cible == "distant"
    # Le disque à dédier vit sur B, pas sur A (corrigé le 27/08/2026).
    assert _ETAPES["stockage_disque"].cible == "distant"
    assert _ETAPES["choisir_adresse"].cible == "distant"
    assert _ETAPES["compte_distant"].cible == "distant"
    assert _ETAPES["verifier_liaison"].cible == "primaire"
    assert _ETAPES["activer_bascule"].cible == "primaire"


def test_chaine_requiert():
    assert _ETAPES["choisir_dossier"].requiert == ("cle_locale",)
    assert _ETAPES["retention_distante"].requiert == ("choisir_dossier",)
    assert _ETAPES["choisir_adresse"].requiert == ("choisir_dossier",)
    assert _ETAPES["compte_distant"].requiert == ("choisir_adresse", "retention_distante")
    assert _ETAPES["verifier_liaison"].requiert == ("compte_distant",)
    assert _ETAPES["activer_bascule"].requiert == ("verifier_liaison",)


def test_types_etapes():
    assert _ETAPES["cle_locale"].type == "commandes"
    assert _ETAPES["choisir_dossier"].type == "speciale"
    assert _ETAPES["choisir_dossier"].action_id == "choisir_dossier_backup_distant"
    assert _ETAPES["retention_distante"].type == "speciale"
    assert _ETAPES["retention_distante"].action_id == "choisir_retention_backup_distant"
    assert _ETAPES["choisir_adresse"].type == "speciale"
    assert _ETAPES["choisir_adresse"].action_id == "choisir_adresse_backup_distant"
    assert _ETAPES["stockage_disque"].type == "manuelle"
    assert _ETAPES["stockage_disque"].optionnelle is True
    # Ces deux étapes doivent lire/injecter une valeur d'une connexion SSH à
    # l'autre (clé publique lue sur A, réglages résolus à l'exécution) : le
    # moteur ne peut pas le faire via une étape "commandes" ordinaire.
    assert _ETAPES["compte_distant"].type == "speciale"
    assert _ETAPES["compte_distant"].action_id == "installer_compte_backup_distant"
    assert _ETAPES["verifier_liaison"].type == "speciale"
    assert _ETAPES["verifier_liaison"].action_id == "verifier_liaison_backup_distant"
    assert _ETAPES["activer_bascule"].type == "speciale"
    assert _ETAPES["activer_bascule"].action_id == "activer_backup_distant"


def test_compte_distant_sans_fenetre():
    # Nouveau compte restreint, rien d'existant touché : plus de fenêtre
    # (02/01/2027) ; l'étape suivante envoie un fichier de test.
    assert _ETAPES["compte_distant"].sensible is False


def test_cle_locale_sans_sudo_ni_passphrase():
    etape = _ETAPES["cle_locale"]
    blob = "\n".join(c.shell for c in etape.commandes) + (etape.verification or "")
    assert "sudo" not in blob
    assert '-N ""' in blob
    assert "ssh-keygen -t ed25519" in blob


def test_cle_locale_idempotente_via_fake_a_etat():
    fake = FakeParcoursSsh(FAKE_ETAT, FAKE_CHECKS)
    etape = _ETAPES["cle_locale"]

    # Avant l'action : le check dit "à faire" (marqueur absent).
    assert fake.run(etape.check).exit_code == 1

    # L'action (génération de la clé) pose le marqueur.
    for commande in etape.commandes:
        fake.run(commande.shell)
    assert fake.run(etape.check).exit_code == 0
    assert fake.run(etape.verification).exit_code == 0
