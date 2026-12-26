"""tests/test_lexique.py — Tests du lexique cliquable (brique 35)."""
from __future__ import annotations

import re

from core.lexique import definition
from core.parcours import charger_tous_les_parcours
from parcours.lexique import LEXIQUE

# Interdits copiés depuis test_parcours.py
_INTERDITS = [
    r"docker system prune",
    r"docker volume prune",
    r"\brm -r\b",
    r"\bmkfs\b",
    r"\bdd ",
]

def test_definition_trouvee():
    """Vérifie qu'on peut récupérer une définition existante (insensible à la casse)."""
    assert definition("pare-feu") is not None
    assert definition("PARE-FEU") is not None
    assert "surveille et contrôle" in definition("pare-feu")

def test_definition_inconnue():
    """Vérifie qu'un terme inconnu renvoie None."""
    assert definition("terme_qui_n_existe_pas") is None

def test_lexique_cles_uniques_insensible_casse():
    """Vérifie qu'aucune clé ne diffère seulement par la casse."""
    cles = list(LEXIQUE.keys())
    cles_lower = [c.lower() for c in cles]
    assert len(cles) == len(set(cles_lower)), "Des clés diffèrent seulement par la casse"

def test_lexique_definitions_non_vides():
    """Vérifie qu'aucune définition n'est vide."""
    for cle, defi in LEXIQUE.items():
        assert defi.strip(), f"La définition pour '{cle}' est vide"

def test_lexique_aucune_commande_interdite():
    """Vérifie l'absence de commandes interdites dans les définitions."""
    for cle, defi in LEXIQUE.items():
        for motif in _INTERDITS:
            assert not re.search(motif, defi), f"Commande interdite dans la définition de '{cle}'"

def test_lexique_aucun_lien_mort():
    """Vérifie que tous les liens lexique: pointent vers une clé existante.
    
    Ceci teste les liens présents dans les parcours et dans les définitions elles-mêmes.
    """
    liens_trouves = []
    
    # Liens dans les définitions
    for defi in LEXIQUE.values():
        liens_trouves.extend(re.findall(r"\]\(lexique:([^\)]+)\)", defi))
        
    # Liens dans les parcours — toutes les zones affichées par la page,
    # description et légendes de commandes comprises.
    for parcours, _, _ in charger_tous_les_parcours():
        liens_trouves.extend(re.findall(r"\]\(lexique:([^\)]+)\)", parcours.description))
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
                    liens_trouves.extend(re.findall(r"\]\(lexique:([^\)]+)\)", texte))
                    
    for lien in liens_trouves:
        assert definition(lien) is not None, f"Lien lexique mort: '{lien}'"
