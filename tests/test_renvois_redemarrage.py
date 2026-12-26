"""Renvois vers « Redémarrer le serveur » — logique pure, sans widgets.

L'ancienne page Santé serveur a été fondue dans le Tableau de bord
(22/11/2026) : la carte « Redémarrer le serveur » vit désormais dans l'onglet
Supervision. Ces tests empêchent qu'un texte ou un lien renvoie de nouveau
l'utilisateur vers une page qui n'existe plus (cas vécu : après une mise à
jour système, l'appli disait encore « Santé → Redémarrer le serveur »).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from core.redemarrage import DESTINATION_REDEMARRAGE

RACINE = Path(__file__).resolve().parent.parent

# Ce que l'utilisateur lit : pages, interface, parcours, contenus pédagogiques.
_SOURCES_LUES = (
    *sorted((RACINE / "modules").glob("*.py")),
    *sorted((RACINE / "ui").glob("*.py")),
    *sorted((RACINE / "parcours").glob("*.py")),
    *sorted((RACINE / "core").glob("*.py")),
    RACINE / "diagnostics.py",
    RACINE / "regles_audit.py",
    RACINE / "postgres_fiches.py",
)

# Tournures qui désignent la Santé comme un ENDROIT de l'appli : « page
# Santé », « l'écran **Santé** », « carte Santé », « Santé → … », « depuis la
# Santé »… Les emplois ordinaires (« Santé des conteneurs indisponible »,
# « Outils → Santé du site » de WordPress) ne sont pas visés.
_RENVOIS_INTERDITS = (
    re.compile(r"\b(page|écran|carte|onglet)\s+\**«?\s*Santé\b"),
    re.compile(r"\bSanté\**\s*(serveur\s*)?\**\s*→"),
    re.compile(r"\b(la|depuis|dans|vers)\s+\**Santé\b"),
)


def _docstrings(arbre: ast.AST) -> set[int]:
    """Identifiants des nœuds qui sont des docstrings (non affichées)."""
    ids = set()
    for noeud in ast.walk(arbre):
        if isinstance(noeud, (ast.Module, ast.ClassDef, ast.FunctionDef,
                              ast.AsyncFunctionDef)):
            corps = getattr(noeud, "body", [])
            if (corps and isinstance(corps[0], ast.Expr)
                    and isinstance(corps[0].value, ast.Constant)
                    and isinstance(corps[0].value.value, str)):
                ids.add(id(corps[0].value))
    return ids


def _textes(fichier: Path):
    """Chaînes littérales d'un fichier, docstrings exclues (les chaînes
    collées sur plusieurs lignes arrivent déjà réunies par `ast`)."""
    arbre = ast.parse(fichier.read_text(encoding="utf-8"))
    exclues = _docstrings(arbre)
    for noeud in ast.walk(arbre):
        if (isinstance(noeud, ast.Constant) and isinstance(noeud.value, str)
                and id(noeud) not in exclues):
            yield noeud.lineno, noeud.value


def test_aucun_texte_ne_renvoie_vers_l_ancienne_page_sante():
    fautes = []
    for fichier in _SOURCES_LUES:
        for ligne, texte in _textes(fichier):
            for motif in _RENVOIS_INTERDITS:
                trouve = motif.search(texte)
                if trouve:
                    fautes.append(f"{fichier.relative_to(RACINE)}:{ligne} « {trouve.group(0)} »")
    assert not fautes, (
        "Renvoi vers l'ancienne page Santé (dire plutôt « Tableau de bord, "
        "onglet Supervision ») :\n" + "\n".join(fautes)
    )


def test_le_redemarrage_mene_au_tableau_de_bord_onglet_supervision():
    from modules.dashboard import DashboardPage
    from ui.main_window import MainWindow

    page, onglet, carte = MainWindow._ALIAS_PAGES[DESTINATION_REDEMARRAGE]
    assert (page, onglet, carte) == ("dashboard", "supervision", "redemarrage")
    assert onglet in DashboardPage._ONGLETS
    # Les événements déjà enregistrés sous l'ancienne source mènent au même
    # endroit (un clic dans l'historique ne doit plus ouvrir les disques).
    assert MainWindow._ALIAS_PAGES["Redémarrer le serveur"] == (page, onglet, carte)
    assert MainWindow._ALIAS_PAGES["supervision"][:2] == (page, onglet)


def _appels_evenement(fichier: Path):
    """(ligne, source, titre) des appels `…evenement(source, titre, …)` dont
    la source est une chaîne littérale."""
    arbre = ast.parse(fichier.read_text(encoding="utf-8"))
    for noeud in ast.walk(arbre):
        if not isinstance(noeud, ast.Call) or len(noeud.args) < 2:
            continue
        nom = getattr(noeud.func, "attr", None) or getattr(noeud.func, "id", "")
        if not str(nom).endswith("evenement"):
            continue
        source, titre = noeud.args[0], noeud.args[1]
        if isinstance(source, ast.Constant) and isinstance(source.value, str):
            texte = titre.value if isinstance(titre, ast.Constant) else ""
            yield noeud.lineno, source.value, str(texte)


def test_les_evenements_du_redemarrage_ne_menent_pas_aux_disques():
    """La source d'un événement est la page qu'ouvre un clic dans
    l'historique : « sante » mène désormais aux disques (page Stockage)."""
    fautes = []
    for fichier in _SOURCES_LUES:
        for ligne, source, titre in _appels_evenement(fichier):
            parle_redemarrage = re.search(r"[Rr]edémarr|Retour du serveur", titre)
            if source == "Redémarrer le serveur" or (source == "sante" and parle_redemarrage):
                fautes.append(f"{fichier.relative_to(RACINE)}:{ligne} ({source})")
    assert not fautes, "Utiliser DESTINATION_REDEMARRAGE :\n" + "\n".join(fautes)
    # Le contrôleur du redémarrage n'a plus aucune trace de l'ancienne page.
    controleur = (RACINE / "ui" / "redemarrage_controleur.py").read_text(encoding="utf-8")
    assert '"sante"' not in controleur


def test_la_page_mises_a_jour_ouvre_la_carte_redemarrer():
    source = (RACINE / "modules" / "updates.py").read_text(encoding="utf-8")
    assert "open_page(DESTINATION_REDEMARRAGE)" in source
