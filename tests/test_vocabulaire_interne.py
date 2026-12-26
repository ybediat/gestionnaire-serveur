"""tests/test_vocabulaire_interne.py — Aucun vocabulaire de fabrication dans les textes affichés.

« Brique » est le nom interne des étapes de construction du projet (`briques/NN-nom.md`).
L'utilisateur ne connaît pas ce découpage : le mot ne doit jamais lui être montré, ni dans
les parcours (tous les champs pédagogiques, titres, légendes, blocs à coller), ni dans le
lexique, ni dans les chaînes de l'interface. Les commentaires et docstrings, eux, restent
libres de citer les briques : ce sont des notes de développement.
"""
from __future__ import annotations

import dataclasses
import re
import tokenize
from pathlib import Path

from core.parcours import charger_tous_les_parcours
from parcours.lexique import LEXIQUE

# « brique », « briques », quelle que soit la casse ; « rubrique » ou « imbriquer » ne
# sont pas concernés grâce aux limites de mot.
_MOT_INTERDIT = re.compile(r"\bbriques?\b", re.IGNORECASE)

# Numéro de brique déguisé : « parcours 27 », « fiche 25 »… Un parcours se désigne par
# son titre ou un lien `fiche:`, jamais par un numéro de fabrication.
_NUMERO_INTERNE = re.compile(r"\b(?:parcours|fiches?)\s+n?°?\s*\d+\b", re.IGNORECASE)

_RACINE = Path(__file__).resolve().parent.parent

# Jeton du texte d'une f-string (Python ≥ 3.12) ; -1 si absent, pour ne jamais correspondre.
_FSTRING_MILIEU = getattr(tokenize, "FSTRING_MIDDLE", -1)


def _textes(objet, chemin: str):
    """Parcourt récursivement un parcours (dataclasses, tuples) et rend (chemin, texte)."""
    if isinstance(objet, str):
        yield chemin, objet
    elif dataclasses.is_dataclass(objet):
        for champ in dataclasses.fields(objet):
            yield from _textes(getattr(objet, champ.name), f"{chemin}.{champ.name}")
    elif isinstance(objet, (tuple, list)):
        for i, element in enumerate(objet):
            yield from _textes(element, f"{chemin}[{getattr(element, 'etape_id', i)}]")


def _extrait(texte: str, debut: int) -> str:
    """Quelques mots autour de l'occurrence, sur une ligne, pour un message d'échec lisible."""
    return texte[max(0, debut - 40):debut + 40].replace("\n", " ")


def test_aucun_parcours_ne_parle_de_brique():
    fautes = []
    for parcours, _, _ in charger_tous_les_parcours():
        for chemin, texte in _textes(parcours, parcours.parcours_id):
            for m in _MOT_INTERDIT.finditer(texte):
                fautes.append(f"{chemin} : …{_extrait(texte, m.start())}…")
    assert not fautes, "« brique » visible par l'utilisateur :\n" + "\n".join(fautes)


def test_aucun_parcours_n_est_designe_par_un_numero_interne():
    fautes = []
    for parcours, _, _ in charger_tous_les_parcours():
        for chemin, texte in _textes(parcours, parcours.parcours_id):
            for m in _NUMERO_INTERNE.finditer(texte):
                fautes.append(f"{chemin} : …{_extrait(texte, m.start())}…")
    assert not fautes, "numéro interne visible par l'utilisateur :\n" + "\n".join(fautes)


def test_le_lexique_ne_parle_pas_de_brique():
    fautes = [
        f"{cle} : …{_extrait(definition, m.start())}…"
        for cle, definition in LEXIQUE.items()
        for m in _MOT_INTERDIT.finditer(definition)
    ]
    assert not fautes, "« brique » dans le lexique :\n" + "\n".join(fautes)


def _chaines_hors_docstrings(fichier: Path):
    """Chaînes littérales d'un fichier Python, sans les docstrings ni les commentaires.

    Une docstring est une chaîne placée seule en début d'instruction : on la reconnaît au
    jeton significatif qui la précède (début de fichier, fin de ligne, indentation)."""
    with fichier.open(encoding="utf-8") as h:
        jetons = list(tokenize.generate_tokens(h.readline))
    precedent = None
    for jeton in jetons:
        if jeton.type == tokenize.STRING:
            docstring = precedent is None or precedent.type in (
                tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
            if not docstring:
                yield jeton.start[0], jeton.string
        elif jeton.type == _FSTRING_MILIEU:
            # Depuis Python 3.12, le texte d'une f-string arrive en jetons séparés.
            yield jeton.start[0], jeton.string
        if jeton.type not in (tokenize.COMMENT, tokenize.NL):
            precedent = jeton


def test_l_interface_ne_parle_pas_de_brique():
    fichiers = [
        *sorted((_RACINE / "modules").glob("*.py")),
        *sorted((_RACINE / "ui").glob("*.py")),
        *sorted((_RACINE / "core").glob("*.py")),
        _RACINE / "main.py",
        _RACINE / "diagnostics.py",
        _RACINE / "postgres_fiches.py",
        _RACINE / "regles_audit.py",
    ]
    fautes = []
    for fichier in fichiers:
        for ligne, chaine in _chaines_hors_docstrings(fichier):
            for m in _MOT_INTERDIT.finditer(chaine):
                fautes.append(f"{fichier.relative_to(_RACINE)}:{ligne} : …{_extrait(chaine, m.start())}…")
    assert not fautes, "« brique » dans une chaîne de l'interface :\n" + "\n".join(fautes)
