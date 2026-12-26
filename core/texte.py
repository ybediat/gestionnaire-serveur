"""core/texte.py — forme de COMPARAISON d'un texte (relecture bêta lot 4, O6).

Une seule règle pour chercher ou comparer un texte lu (saisie, sortie d'un
outil, nom de fichier) : sans accents, sans casse, et tous les blancs Unicode
(espace insécable, espace fine, tabulation…) ramenés à une seule espace.
« Été 2026 », « ete 2026 » et « ÉTÉ 2026 » (espace insécable copiée-collée)
donnent ainsi la même forme. À n'utiliser QUE pour comparer : le texte
affiché ou renvoyé au serveur reste celui d'origine.
"""
from __future__ import annotations

import unicodedata


def normaliser_comparaison(texte) -> str:
    """Forme comparable de `texte` (None → "")."""
    brut = unicodedata.normalize("NFKD", str(texte or ""))
    sans_accents = "".join(c for c in brut if not unicodedata.combining(c))
    # `split()` sans argument coupe sur TOUS les blancs Unicode, insécables compris.
    return " ".join(sans_accents.casefold().split())
