"""ui/icones.py — icônes SVG de navigation, recolorées et mises en cache.

Les fichiers de `assets/icons/` sont dessinés en noir ; `icone(nom, couleur)`
les rend à la couleur demandée par composition (`SourceIn`), met le `QIcon` en
cache par `(nom, couleur, taille)`, et **tolère un fichier manquant** : la barre
latérale retombe alors sur l'emoji historique (`EMOJI_REPLI`), puis sur « • ».
Rien ne plante si le dossier `assets/icons/` est absent.

Le motif de recherche de ressource (`common_styles.resource_path`) est partagé
avec `set_window_icon` et le chargement des polices — compatible dev, PyInstaller
et Nuitka.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from common_styles import resource_path

_DOSSIER = resource_path(os.path.join("assets", "icons"))
_CACHE: dict[tuple, QIcon] = {}

# Emoji de repli quand le SVG correspondant n'existe pas (mêmes symboles que la
# table `_PAGE_ICONS` d'origine de `ui/main_window.py`).
EMOJI_REPLI = {
    "accueil": "🏠", "dashboard": "📊", "logs": "📜", "console": "⌨️", "fichiers": "🗂️", "stockage": "🗄️",
    "apps": "📦", "sauvegardes": "💾", "restauration": "↩️", "updates": "⬆️", "sante": "🩺",
    "postgres": "🐘", "depannage": "🔎", "audit": "📋", "services": "🧩",
    "securite": "🔒", "installation": "🧭",
}


def a_svg(nom: str) -> bool:
    """Vrai si `assets/icons/<nom>.svg` existe (choix icône vs emoji côté appel)."""
    return os.path.isfile(os.path.join(_DOSSIER, f"{nom}.svg"))


def emoji(nom: str) -> str:
    """Emoji de repli pour `nom`, ou « • » si inconnu."""
    return EMOJI_REPLI.get(nom, "•")


def _rendre(chemin: str, couleur: str, taille: int) -> QPixmap | None:
    renderer = QSvgRenderer(chemin)
    if not renderer.isValid():
        return None
    pm = QPixmap(taille, taille)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    renderer.render(p, QRectF(0, 0, taille, taille))
    # Le SVG est opaque noir : on garde sa forme (alpha) et on la teinte.
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(pm.rect(), QColor(couleur))
    p.end()
    return pm


def logo_pixmap(taille: int = 56, ratio: float = 1.0) -> QPixmap | None:
    """Logo de l'appli (`assets/logo.svg`, couleurs propres, pas de teinte).

    `ratio` = `devicePixelRatio` de l'écran, pour rester net en haute densité.
    `None` si le fichier manque : l'appelant n'affiche simplement pas de logo.
    """
    renderer = QSvgRenderer(resource_path(os.path.join("assets", "logo.svg")))
    if not renderer.isValid():
        return None
    px = max(1, round(taille * ratio))
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    renderer.render(p, QRectF(0, 0, px, px))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def icone(nom: str, couleur: str = "#000000", taille: int = 40) -> QIcon:
    """`QIcon` teinté pour `nom`. `QIcon` vide (sans lever) si le SVG manque."""
    cle = (nom, couleur, taille)
    en_cache = _CACHE.get(cle)
    if en_cache is not None:
        return en_cache
    chemin = os.path.join(_DOSSIER, f"{nom}.svg")
    icon = QIcon()
    if os.path.isfile(chemin):
        pm = _rendre(chemin, couleur, taille)
        if pm is not None:
            icon = QIcon(pm)
    _CACHE[cle] = icon
    return icon
