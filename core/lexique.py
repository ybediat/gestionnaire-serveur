"""core/lexique.py — Logique de recherche dans le lexique (brique 35).

Fournit la fonction de résolution des termes pour les liens `[terme](lexique:id)`.
"""
from __future__ import annotations

from parcours.lexique import LEXIQUE


def definition(terme: str) -> str | None:
    """Retourne la définition Markdown associée au terme, ou None si inconnu.

    La recherche est insensible à la casse.
    """
    terme_lower = terme.lower()
    return LEXIQUE.get(terme_lower)
