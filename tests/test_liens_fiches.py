"""tests/test_liens_fiches.py — liens `fiche:<id>` et rendu de lecture.

Le lien `[texte](fiche:usage_box)` ouvre une fiche dans une fenêtre compagnon
(lecture seule) à côté d'un parcours d'installation. Deux garanties, testées
comme des DONNÉES (sans Qt) :

1. `fiche_en_markdown` rend bien un parcours en document de lecture ;
2. aucun lien `fiche:` livré ne pointe vers un parcours inexistant (jumeau du
   test anti-lien-mort du lexique).
"""
from __future__ import annotations

import re

from core.parcours import charger_tous_les_parcours, fiche_en_markdown, pages_fiche


def _ids_charges() -> set[str]:
    return {p.parcours_id for p, _, _ in charger_tous_les_parcours()}


def _premier_parcours():
    charges = charger_tous_les_parcours()
    assert charges, "Aucun parcours chargé"
    return charges[0][0]


# ── Rendu de lecture ────────────────────────────────────────────────────────
def test_fiche_en_markdown_contient_titres():
    """Le document reprend le titre du parcours et de chacune de ses étapes."""
    parcours = _premier_parcours()
    doc = fiche_en_markdown(parcours)
    assert parcours.titre in doc
    for etape in parcours.etapes:
        assert etape.titre in doc


def test_fiche_en_markdown_substitue_les_jetons():
    """Les jetons `__HOST__`/`__USER__` sont remplacés quand `jetons` est fourni."""
    for parcours, _, _ in charger_tous_les_parcours():
        jetons = {"__HOST__": "mon-serveur.example", "__USER__": "yannis"}
        doc = fiche_en_markdown(parcours, jetons)
        assert "__HOST__" not in doc
        assert "__USER__" not in doc


def test_fiche_en_markdown_est_pur():
    """Deux rendus identiques : la fonction n'a pas d'effet de bord (pas d'aléa)."""
    parcours = _premier_parcours()
    assert fiche_en_markdown(parcours) == fiche_en_markdown(parcours)


# ── Pagination (une étape = une page) ───────────────────────────────────────
def test_pages_fiche_intro_puis_une_page_par_etape():
    """Page 0 = introduction (titre + description), puis une page par étape."""
    for parcours, _, _ in charger_tous_les_parcours():
        pages = pages_fiche(parcours)
        assert len(pages) == 1 + len(parcours.etapes)
        assert pages[0][0] == "Introduction"
        assert parcours.titre in pages[0][1]
        for etape, (titre_page, corps) in zip(parcours.etapes, pages[1:]):
            # Une étape de voie porte en plus le nom de sa voie : « Titre (Voie) ».
            assert titre_page.startswith(etape.titre)
            assert etape.titre in corps


def test_pages_fiche_substitue_les_jetons():
    """Aucun jeton résiduel dans une page quand `jetons` est fourni."""
    for parcours, _, _ in charger_tous_les_parcours():
        for _titre, corps in pages_fiche(parcours, {"__HOST__": "h", "__USER__": "u"}):
            assert "__HOST__" not in corps
            assert "__USER__" not in corps


def test_fiche_en_markdown_est_le_join_des_pages():
    """Le rendu complet reste la concaténation des pages (une seule vérité)."""
    parcours = _premier_parcours()
    attendu = "\n\n".join(corps for _titre, corps in pages_fiche(parcours))
    assert fiche_en_markdown(parcours) == attendu


# ── Anti-lien-mort ──────────────────────────────────────────────────────────
def test_aucun_lien_fiche_mort():
    """Tout lien `fiche:` d'un parcours pointe vers un parcours_id chargé.

    On balaie les mêmes zones que le test anti-lien-mort du lexique : description,
    textes pédagogiques de chaque étape, et légendes des commandes.
    """
    ids = _ids_charges()
    liens: list[str] = []
    for parcours, _, _ in charger_tous_les_parcours():
        liens.extend(re.findall(r"\]\(fiche:([^\)]+)\)", parcours.description))
        for etape in parcours.etapes:
            textes = [
                etape.explication,
                etape.essentiel,
                etape.aller_plus_loin,
                etape.aide_echec,
                etape.bilan,
            ]
            textes.extend(c.legende for c in etape.commandes)
            for texte in textes:
                if texte:
                    liens.extend(re.findall(r"\]\(fiche:([^\)]+)\)", texte))

    assert liens, "Aucun lien fiche: trouvé — le câblage d'acces_services a disparu ?"
    for lien in liens:
        assert lien in ids, f"Lien fiche mort : '{lien}' (aucun parcours de cet id)"
