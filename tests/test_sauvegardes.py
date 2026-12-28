"""Tests de la brique 37 (Page Sauvegardes unifiée).

Couvre les fonctions pures du composite : ligne « Où ? » du bandeau selon la
destination, état du bandeau alimenté par les chips, et décorateur de services
qui intercepte `backups`/`auto_backup` mais transmet TOUJOURS au
`set_status_chip` d'origine sans toucher aux autres champs.

Importer `modules.sauvegardes` charge PySide6 mais n'instancie aucun widget.
"""
from dataclasses import dataclass

from modules.sauvegardes import (
    EtatBandeau,
    _onglets,
    decorer_services,
    ligne_destination,
)


# ------------------------------------------------------------------- _onglets
def test_onglets_porte_les_trois_entrees_dans_l_ordre():
    """`_onglets` ignore `services` (les modules embarqués sont liés à
    l'import) : `None` suffit à l'appeler."""
    noms = [nom for nom, _titre, _module in _onglets(None)]
    assert noms == ["applications", "planning", "copies"]


def test_les_anciens_noms_d_onglets_restent_acceptes():
    from modules.sauvegardes import nom_onglet

    connus = {nom for nom, _titre, _module in _onglets(None)}
    for ancien in ("historique", "couverture", "automatisation", "destination"):
        assert nom_onglet(ancien) in connus
    assert nom_onglet(" Planning ") == "planning"
    assert nom_onglet(None) == ""


class _Dest:
    """Vue minimale d'une destination (juste le `kind` et le `dir`)."""

    def __init__(self, kind, directory=""):
        self.kind = kind
        self.dir = directory


# --------------------------------------------------------- ligne_destination
def test_ligne_destination_interne():
    texte, niveau = ligne_destination(_Dest("interne", "/mnt/backup"))
    # Ni rouge ni vert : une panne du serveur emporterait aussi ces copies.
    assert niveau == "info"
    assert "serveur lui-même" in texte
    assert "/mnt/backup" in texte
    assert "⚠" not in texte


def test_ligne_destination_externe_chiffre():
    texte, niveau = ligne_destination(_Dest("externe_chiffre", "/mnt/crypt"))
    assert niveau == "ok"
    assert "chiffré" in texte
    assert "⚠" not in texte


def test_ligne_destination_externe_clair():
    texte, niveau = ligne_destination(_Dest("externe_clair", "/mnt/crypt"))
    assert niveau == "warning"          # le ⚠ n'apparaît que pour le clair
    assert "⚠" in texte
    assert "NON CHIFFRÉ" in texte


def test_ligne_ou_prefere_l_etat_constate():
    """Révision du 27/09/2026 : le chip `destination` (émis après un scan) prime
    sur la configuration — un disque configuré mais non monté n'est jamais vert."""
    from modules.sauvegardes import ligne_ou

    dest = _Dest("externe_chiffre", "/mnt/crypt")
    assert ligne_ou(dest, ("pas encore d'information", "info")) == ligne_destination(dest)
    texte, niveau = ligne_ou(
        dest, ("Sauvegardes : Disque de sauvegarde NON MONTÉ — les sauvegardes échouent",
               "danger"))
    assert niveau == "danger" and texte.startswith("Disque de sauvegarde NON MONTÉ")


# ------------------------------------------------------------- EtatBandeau
def test_etat_bandeau_defauts():
    etat = EtatBandeau()
    assert etat.ligne("backups") == ("pas encore d'information", "info")
    assert etat.ligne("auto_backup") == ("pas encore d'information", "info")


def test_etat_bandeau_maj_bonne_ligne():
    etat = EtatBandeau()

    assert etat.maj("backups", "postgres il y a 3 j", "ok") is True
    assert etat.ligne("backups") == ("postgres il y a 3 j", "ok")
    # L'autre ligne n'a pas bougé.
    assert etat.ligne("auto_backup") == ("pas encore d'information", "info")

    assert etat.maj("auto_backup", "désactivées", "warning") is True
    assert etat.ligne("auto_backup") == ("désactivées", "warning")
    assert etat.ligne("backups") == ("postgres il y a 3 j", "ok")


def test_etat_bandeau_chip_inconnu_passe_au_travers():
    etat = EtatBandeau()
    assert etat.maj("sante", "tout va bien", "ok") is False
    # Rien n'a changé.
    assert etat.ligne("backups") == ("pas encore d'information", "info")
    assert etat.ligne("auto_backup") == ("pas encore d'information", "info")


# --------------------------------------------------------- decorer_services
@dataclass
class _FakeServices:
    """Sous-ensemble d'AppServices suffisant pour tester le décorateur."""

    set_status_chip: object
    ssh: object = "ssh-sentinelle"
    evenement: object = "evt-sentinelle"


def test_decorer_transmet_toujours_et_intercepte():
    recus_original = []
    recus_intercepteur = []
    services = _FakeServices(set_status_chip=lambda *a: recus_original.append(a))

    decores = decorer_services(
        services, lambda *a: recus_intercepteur.append(a)
    )

    # Chip suivi : intercepté ET transmis.
    decores.set_status_chip("backups", "texte", "ok")
    # Chip inconnu : l'intercepteur le voit aussi (il décide seul), mais surtout
    # il est TOUJOURS transmis au set_status_chip d'origine.
    decores.set_status_chip("sante", "autre", "danger")

    assert recus_original == [("backups", "texte", "ok"), ("sante", "autre", "danger")]
    assert recus_intercepteur == [("backups", "texte", "ok"), ("sante", "autre", "danger")]


def test_decorer_laisse_les_autres_champs_intacts():
    services = _FakeServices(set_status_chip=lambda *a: None)
    decores = decorer_services(services, lambda *a: None)

    assert decores.ssh == "ssh-sentinelle"
    assert decores.evenement == "evt-sentinelle"
    # L'original n'est pas muté.
    assert services.set_status_chip is not decores.set_status_chip
