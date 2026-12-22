"""Fuseau horaire de ce PC pour l'étape « Régler le fuseau horaire » (07/12/2026)."""
from core.fuseau import FUSEAU_PAR_DEFAUT, fuseau_du_pc, fuseau_valide


def test_noms_iana_acceptes_et_normalises():
    assert fuseau_valide("Europe/Paris") == "Europe/Paris"
    assert fuseau_valide(" America/Montreal ") == "America/Montreal"
    assert fuseau_valide("America/Argentina/Salta") == "America/Argentina/Salta"


def test_noms_douteux_refuses():
    # Rien qui puisse sortir de l'argument de la commande `timedatectl`.
    for nom in ("Europe/Paris; reboot", "../etc/passwd", "Europe Paris", "", None,
                "$(id)", "Europe/Paris\nx", "a/b/c/d"):
        assert fuseau_valide(nom) == "", nom


def test_utc_vaut_pc_non_regle():
    for nom in ("UTC", "Etc/UTC", "GMT", "etc/utc"):
        assert fuseau_valide(nom) == ""


def test_lecture_du_pc_toujours_utilisable():
    # Quel que soit le PC (UTC dans le cloud), le résultat est un nom propre.
    assert fuseau_valide(fuseau_du_pc()) == fuseau_du_pc()
    assert FUSEAU_PAR_DEFAUT == "Europe/Paris"


def test_etape_base_saine_utilise_le_jeton():
    from parcours.base_saine import get_parcours

    etape = next(e for e in get_parcours().etapes if e.etape_id == "fuseau_horaire")
    assert "__FUSEAU__" in etape.check
    assert [c.shell for c in etape.commandes] == ["sudo timedatectl set-timezone __FUSEAU__"]
    assert "Europe/Paris" not in etape.check
