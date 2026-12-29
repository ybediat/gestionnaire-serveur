"""
Palette de couleurs et styles Qt partagés du Gestionnaire Serveur.

Copie autonome empruntée au projet GUSH Master-30000 — pas un fichier synchronisé
avec lui : GUSH Master a depuis sa propre copie séparée, et heureusement, sans
quoi le moindre changement ici risquerait de casser l'autre appli. Tous les
modules de CETTE appli utilisent ces couleurs et styles pour une apparence
cohérente.
"""

# ============================================================================
#                           PALETTE DE COULEURS
# ============================================================================

import hashlib
import math
import os
import sys
import tempfile

# `winreg` n'existe que sous Windows : sans cette garde, l'appli plantait
# dès l'import sous Linux. Ailleurs, on retombe sur le thème clair.
try:
    import winreg
except ImportError:
    winreg = None

# ============================================================================
#                           DÉTECTION DU MODE SYSTÈME
# ============================================================================

def is_system_dark_mode():
    """Retourne True si le système est en mode sombre (Windows 10/11)."""
    if winreg is None:
        return False  # Hors Windows : pas de registre, mode clair
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0,
            winreg.KEY_READ,
        ) as key:
            value = winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
            return value == 0  # 0 = mode sombre, 1 = mode clair
    except Exception:
        return False  # Par défaut, on suppose mode clair

# ============================================================================
#                           PALETTES DE COULEURS
# ============================================================================

# Palette pour le mode clair (relooking 2026).
# Principe : surfaces neutres légèrement bleutées, UNE couleur d'accent (bleu
# canard), la couleur des états réservée à ce qui demande l'attention. L'orange
# ne sert plus qu'au focus clavier et aux rares mises en avant.
LIGHT_COLORS = {
    # Couleurs de fond
    'bg': '#f3f5f7',             # Fond général de la fenêtre
    'card_bg': '#ffffff',        # Cartes / panneaux
    'table_bg': '#ffffff',       # Tableaux et zones de texte

    # Couleurs principales
    'primary': '#02506e',        # Bleu canard : seule couleur d'accent
    'primary_hover': '#013f58',
    'primary_pressed': '#00324a',
    'primary_canard': '#0e7c86',
    'primary_soft': '#e1eef3',   # Fond léger teinté d'accent (sélection, pastille)
    'on_primary': '#ffffff',     # Texte posé SUR un fond `primary`

    # Couleurs d'accentuation
    'accent': '#e8920f',         # Orange : focus clavier, mises en avant rares
    'accent_alt': '#6f5a94',
    'accent_alt_hover': '#5d4a80',
    'accent_alt_pressed': '#4b3b6b',

    # Texte
    'text_primary': '#16212c',
    'text_secondary': '#5d6977',
    'text_light': '#8994a1',

    # États (couleur de texte/trait) + fond léger assorti pour les pastilles
    'success': '#2f7d4f',
    'success_hover': '#276a43',
    'success_pressed': '#1f5636',
    'success_log': '#006826',
    'success_soft': '#e5f3ea',
    'danger': '#b23b37',
    'danger_hover': '#99312e',
    'danger_pressed': '#802825',
    'danger_soft': '#fbe7e6',
    'warning': '#9a5d06',
    'warning_hover': '#824e05',
    'warning_pressed': '#6b4004',
    'warning_soft': '#fbf0dc',
    'info': '#2563eb',
    'on_status': '#ffffff',      # Texte posé SUR un fond success/danger/warning
    # Bouton « recharger » (ardoise) : base = text_secondary, ces deux teintes
    # pour hover/pressed.
    'reload_hover': '#4a5562',
    'reload_pressed': '#3a434e',

    # Bordures et séparateurs
    'border': '#dfe4ea',
    'border_light': '#eceff3',
    'border_focus': '#02506e',   # Focus = accent unique (plus d'orange)
    'border_hover': '#c5ccd5',

    # Backgrounds alternatifs
    'bg_alt': '#eef1f4',
    'bg_hover': '#e8ecf0',
    'bg_selected': '#e1eef3',
    'collapsible_header_bg': '#f3f5f7',

    # Barre latérale (neutre, plus de grand aplat bleu)
    'sidebar_bg': '#eceff2',
    'sidebar_hover': '#e2e6ea',
    'sidebar_active': '#dde2e7',

    # Sélection de texte dans les champs
    'selection_bg': '#cfe3ec',
    'selection_fg': '#02506e',

    # Ascenseurs (poignée)
    'scrollbar': '#c9d0d8',
    'scrollbar_hover': '#9aa5b1',

    # États désactivés
    'disabled_bg': '#eef1f4',
    'disabled_text': '#9aa4b0',
    'disabled_border': '#e2e6eb',
}

# Palette pour le mode sombre (relooking 2026).
# Gris anthracite neutre, surfaces posées en couches (fond < barre latérale <
# cartes). L'accent est éclairci pour rester lisible comme TEXTE sur fond
# sombre ; posé en FOND, il porte un texte sombre (`on_primary`) — c'était la
# cause des boutons illisibles (texte bleu nuit sur bleu canard). Chaque couleur
# de texte garde un contraste d'au moins 4,5:1 sur les cartes (norme WCAG AA).
DARK_COLORS = {
    # Couleurs de fond
    'bg': '#1c1f23',             # Fond général
    'card_bg': '#25292e',        # Cartes / panneaux
    'table_bg': '#25292e',       # Tableaux

    # Couleurs principales
    'primary': '#4fa8cc',        # Bleu canard éclairci
    'primary_hover': '#6bbad9',
    'primary_pressed': '#3d8fb0',
    'primary_canard': '#2aa6a8',
    'primary_soft': '#1d3440',
    'on_primary': '#0d1c23',

    # Couleurs d'accentuation
    'accent': '#f0a840',
    'accent_alt': '#b39ad0',
    'accent_alt_hover': '#c5b0de',
    'accent_alt_pressed': '#9c80bd',

    # Texte
    'text_primary': '#eceff3',
    'text_secondary': '#a6afba',
    'text_light': '#8a94a0',

    # États
    'success': '#6cc48c',
    'success_hover': '#85d1a1',
    'success_pressed': '#56ad76',
    'success_log': '#5fbf80',
    'success_soft': '#1f3328',
    'danger': '#f08884',
    'danger_hover': '#f4a19e',
    'danger_pressed': '#dd6f6b',
    'danger_soft': '#3d2423',
    'warning': '#e5ad55',
    'warning_hover': '#ecbe74',
    'warning_pressed': '#d0963c',
    'warning_soft': '#3a2e1a',
    'info': '#6db3dc',
    'on_status': '#1c1f23',
    'reload_hover': '#bcc4ce',
    'reload_pressed': '#8f99a5',

    # Bordures et séparateurs
    'border': '#353a41',
    'border_light': '#2d3238',
    'border_focus': '#4fa8cc',
    'border_hover': '#4a515a',

    # Backgrounds alternatifs
    'bg_alt': '#22262b',
    'bg_hover': '#2c3137',
    'bg_selected': '#1d3440',
    'collapsible_header_bg': '#22262b',

    # Barre latérale
    'sidebar_bg': '#181a1e',
    'sidebar_hover': '#24282d',
    'sidebar_active': '#2c3137',

    # Sélection de texte dans les champs
    'selection_bg': '#2b5568',
    'selection_fg': '#eceff3',

    # Ascenseurs (poignée)
    'scrollbar': '#454c55',
    'scrollbar_hover': '#5c6570',

    # États désactivés
    'disabled_bg': '#24282d',
    'disabled_text': '#6f7883',
    'disabled_border': '#30353b',
}

# ============================================================================
#                    CHOIX DU THÈME (Affichage > Thème…)
# ============================================================================
# Valeurs enregistrées dans la configuration (clé globale « theme »).
MODES_THEME = {
    "systeme": "Comme Windows",
    "clair": "Clair",
    "sombre": "Sombre",
}


def normaliser_mode_theme(valeur) -> str:
    """« Système », « SOMBRE », « clair » → clé de MODES_THEME. Inconnu → « systeme ».

    Lecture normalisée (accents, casse, espaces) : une valeur retouchée à la
    main dans config.json ne doit pas faire planter le démarrage.
    """
    import unicodedata
    texte = unicodedata.normalize("NFKD", str(valeur or ""))
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = " ".join(texte.replace("\u00a0", " ").split()).lower()
    return texte if texte in MODES_THEME else "systeme"


def palette_du_mode(mode, systeme_sombre: bool) -> dict:
    """Palette à utiliser pour un mode donné (« systeme » suit Windows)."""
    mode = normaliser_mode_theme(mode)
    if mode == "systeme":
        return DARK_COLORS if systeme_sombre else LIGHT_COLORS
    return DARK_COLORS if mode == "sombre" else LIGHT_COLORS


# COPIE de la palette (jamais LIGHT_COLORS/DARK_COLORS eux-mêmes) : `choisir_theme`
# la remplit EN PLACE, pour que les modules qui ont fait `from common_styles
# import COLORS` voient la palette choisie.
COLORS = dict(palette_du_mode("systeme", is_system_dark_mode()))

# ============================================================================
#                    JETONS DE MISE EN FORME (relooking sobre)
# ============================================================================
# Une seule échelle, consommée par toutes les fonctions de style ci-dessous :
# régler la respiration de l'appli se fait ici, pas fonction par fonction.
RADIUS = 8          # coins arrondis standards (cartes, boutons, champs)
RADIUS_SM = 6       # petits éléments (indicateurs, items de liste)
RADIUS_PILL = 10    # pastilles / chips
PAD_V = 6           # marge verticale interne d'un contrôle
PAD_H = 14          # marge horizontale interne d'un contrôle
GAP = 10            # espacement courant entre éléments
FONT_PT = 14        # taille de police de base de l'interface (px, via QSS)
FONT_PT_SM = 13     # texte secondaire / libellés denses
FONT_PT_TITRE = 22  # titre de page
FONT_PT_KPI = 20    # grand chiffre d'une tuile d'indicateur
# Compléments (page des parcours, 24/12/2026) : mêmes rôles partout, plutôt que
# des calculs sur les jetons ci-dessus dans chaque page.
PAD_XS = 4          # marge interne serrée (bandeaux d'une ligne)
GAP_SM = 8          # petit espacement (éléments d'une même ligne, pastilles)
GAP_MD = 12         # espacement moyen
GAP_LG = 16         # espacement large (marge d'un bloc mis en avant)
GAP_XL = 18         # entre deux rangées de cartes
LISERE = 4          # liseré gauche coloré d'un encart d'état (verdict, bandeau)
FONT_PT_XS = 12     # mentions, compteurs, pastilles
FONT_PT_CARTE = 15  # titre d'une carte
FONT_PT_MOYEN = 16  # titre d'une carte mise en avant, texte de lecture agrandi
FONT_PT_SECTION = 18  # titre de section dans une page
TAILLE_ICONE_CARTE = 22  # côté de l'icône d'une carte (px)
BORDURE_ACCENT = 4  # liseré de couleur à gauche d'un bandeau ou d'une carte
MONO_FAMILY = "'Cascadia Mono', 'Consolas', 'Courier New', monospace"

# Pile de polices de l'interface. La famille réellement chargée depuis
# `assets/fonts/` est placée en tête par `appliquer_theme_application()` — cette
# valeur par défaut ne sert qu'à un appel direct à `get_complete_stylesheet()`
# (hors thème appliqué). Repli sur les polices système si aucun fichier présent.
_REPLI_UI = "'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif"
UI_FONT_STACK = f"'Faune Text', {_REPLI_UI}"
UI_FONT_STACK_DISPLAY = f"'Faune Text', {_REPLI_UI}"

# ============================================================================
#                           COULEURS DES STATUTS GUSH
# ============================================================================
STATUS_COLORS = {
    "commission": COLORS['text_light'],        # Gris
    "refus commission": "#000000",  # Noir
    "admissible": COLORS['primary'], # Bleu GUSH (#02506e)
    "admis": COLORS['success'],             # Vert
    "refus usager": COLORS['danger'],      # Rouge
    "refus structure": COLORS['danger'],   # Rouge
}


def choisir_theme(mode) -> None:
    """Pose la palette du mode choisi, AVANT la construction de l'interface.

    Appelé par `main.py` juste après la lecture de la configuration, avant
    `appliquer_theme_application` et avant l'import des pages : les styles
    sont calculés à la construction des widgets, un changement en cours de
    route ne s'applique donc qu'au prochain lancement (le dialogue le dit).
    """
    COLORS.clear()
    COLORS.update(palette_du_mode(mode, is_system_dark_mode()))
    STATUS_COLORS.update({
        "commission": COLORS['text_light'],
        "admissible": COLORS['primary'],
        "admis": COLORS['success'],
        "refus usager": COLORS['danger'],
        "refus structure": COLORS['danger'],
    })


# ============================================================================
#                           STYLES RÉUTILISABLES
# ============================================================================

def get_main_window_style():
    """Style pour la fenêtre principale"""
    return f"""
        QMainWindow {{
            background-color: {COLORS['bg']};
            border: 1px solid {COLORS['border']};
            border-radius: 10px;
        }}
    """


def get_card_frame_style():
    """Style pour les cartes/panneaux conteneurs"""
    return f"""
        QFrame {{
            font-size: {FONT_PT_SM}px;
            font-family: {UI_FONT_STACK};
        }}
    """


def _button_style(bg: str, fg: str, hover: str, pressed: str,
                  bordure: str | None = None) -> str:
    """Fabrique commune d'un style de bouton plein, ou bordé si `bordure`.

    Trois niveaux suffisent (repère Windows 11) : principal (aplat d'accent),
    secondaire (surface + fin trait), discret (sans fond ni trait). Les aplats
    de couleur d'état (vert, rouge, ambre) restent pour les confirmations.
    """
    base_bg = bg
    ligne_bordure = f"1px solid {bordure}" if bordure else "none"
    return f"""
        QPushButton {{
            background-color: {base_bg};
            color: {fg};
            border: {ligne_bordure};
            border-radius: {RADIUS}px;
            padding: {PAD_V}px {PAD_H}px;
            min-height: 18px;
            font-size: {FONT_PT_SM}px;
            font-family: {UI_FONT_STACK};
            font-weight: 500;
        }}
        QPushButton:hover {{
            background-color: {hover};
            {"border-color: " + COLORS['border_hover'] + ";" if bordure else ""}
        }}
        QPushButton:pressed {{
            background-color: {pressed};
        }}
        QPushButton:disabled {{
            background-color: {"transparent" if bg == "transparent" else COLORS['disabled_bg']};
            color: {COLORS['disabled_text']};
            border: {f"1px solid {COLORS['disabled_border']}" if bordure else "none"};
        }}
    """


def get_button_style():
    """Bouton principal : aplat d'accent, texte `on_primary`."""
    return _button_style(
        COLORS['primary'], COLORS['on_primary'],
        COLORS['primary_hover'], COLORS['primary_pressed'],
    )


def get_secondary_button_style():
    """Bouton secondaire : surface de carte, fin trait, texte courant."""
    return _button_style(
        COLORS['card_bg'], COLORS['text_primary'],
        COLORS['bg_hover'], COLORS['sidebar_active'],
        bordure=COLORS['border'],
    )


def get_subtle_button_style():
    """Bouton discret : ni fond ni trait, un fond léger au survol.

    Pour les actions de second plan d'une barre de commandes (Démarrer,
    Arrêter…) : elles restent accessibles sans voler la vedette à l'action
    principale. Une action risquée garde sa confirmation (`confirm_action`).
    """
    return _button_style(
        "transparent", COLORS['text_primary'],
        COLORS['bg_hover'], COLORS['sidebar_active'],
    )


def get_success_button_style():
    """Ancien bouton vert « action positive » : c'est l'action principale d'un
    écran, il prend donc désormais le style principal (relooking 2026)."""
    return get_button_style()


def get_danger_button_style():
    """Style pour les boutons de danger (rouge)"""
    return _button_style(
        COLORS['danger'], COLORS['on_status'],
        COLORS['danger_hover'], COLORS['danger_pressed'],
    )


def get_warning_button_style():
    """Ancien bouton ambre « attention » : un bouton secondaire suffit, la mise
    en garde est portée par la confirmation (`confirm_action`) et son texte."""
    return get_secondary_button_style()


def get_reload_button_style():
    """Boutons de rechargement : désormais un bouton secondaire (plus d'aplat ardoise)."""
    return get_secondary_button_style()


def get_accent_alt_button_style():
    """Ancien bouton violet : secondaire (une seule couleur d'accent)."""
    return get_secondary_button_style()


def get_title_style():
    """Titre de page : couleur du texte, plus grand (la couleur est réservée aux états)."""
    return f"""
        font-size: {FONT_PT_TITRE}px;
        font-weight: 600;
        color: {COLORS['text_primary']};
        padding: 4px 2px;
        font-family: {UI_FONT_STACK_DISPLAY};
        letter-spacing: -0.3px;
    """


def get_subtitle_style():
    """Sous-titre : couleur du texte, graisse semi-grasse."""
    return f"""
        font-size: {FONT_PT}px;
        font-weight: 600;
        color: {COLORS['text_primary']};
        padding: 4px 2px;
        font-family: {UI_FONT_STACK};
        letter-spacing: 0.1px;
    """


def get_section_title_style():
    """Style pour les titres de section — uppercase discret"""
    return f"""
        font-size: 11px;
        font-weight: 600;
        color: {COLORS['text_light']};
        padding-bottom: 4px;
        letter-spacing: 0.8px;
    """


# Chemin (viewBox 24, trait 2px) des deux chevrons utilisés par les flèches de
# QComboBox/QDateEdit/QSpinBox — même dessin que assets/icons/chevron_droit.svg.
_CHEMINS_FLECHE = {
    "bas": "M6 9l6 6 6-6",
    "haut": "M6 15l6-6 6 6",
    # Coche des cases cochées (même mécanique de fichier teinté que les chevrons).
    "coche": "M5 12.5l4.5 4.5L19 7.5",
}
_CHEMIN_FLECHES_CACHE: dict[tuple[str, str], str] = {}


def _chemin_fleche_svg(direction: str, couleur: str) -> str:
    """Chemin d'un petit chevron SVG teinté `couleur`, pour `image: url(...)` en QSS.

    Qt ne recolore pas une image référencée depuis une feuille de style, et ne
    lit pas non plus une data URI (vérifié : `image: url(data:image/svg+xml;
    base64,…)` ne s'affiche pas) — seul un VRAI fichier sur disque fonctionne.
    Comme la couleur dépend du thème (clair/sombre), on écrit ce petit fichier
    à la volée dans le dossier temporaire système, une fois par (direction,
    couleur), plutôt que de figer une couleur dans un SVG suivi par git.
    """
    cle = (direction, couleur)
    chemin = _CHEMIN_FLECHES_CACHE.get(cle)
    if chemin and os.path.isfile(chemin):
        return chemin
    trace = _CHEMINS_FLECHE[direction]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{couleur}" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round"><path d="{trace}"/></svg>'
    )
    nom = f"gs_fleche_{direction}_{hashlib.md5(couleur.encode()).hexdigest()[:8]}.svg"
    chemin_disque = os.path.join(tempfile.gettempdir(), nom)
    with open(chemin_disque, "w", encoding="utf-8") as f:
        f.write(svg)
    # QSS n'accepte que des slashs, y compris sous Windows.
    chemin = chemin_disque.replace(os.sep, "/")
    _CHEMIN_FLECHES_CACHE[cle] = chemin
    return chemin


def get_input_style():
    """Style pour les champs de saisie (QLineEdit, QComboBox, etc.)

    Champ « 2026 » : fond de carte, filet fin ; au focus, le filet passe à
    l'accent et le bas s'épaissit (soulignement façon Fluent). Le padding bas
    perd 1 px au focus pour que la hauteur du champ ne bouge pas.
    """
    return f"""
        QLineEdit, QComboBox, QDateEdit {{
            border: 1px solid {COLORS['border_hover']};
            border-radius: {RADIUS_SM}px;
            padding: {PAD_V}px 10px;
            background-color: {COLORS['card_bg']};
            color: {COLORS['text_primary']};
            font-size: {FONT_PT_SM}px;
            font-family: {UI_FONT_STACK};
            selection-background-color: {COLORS['selection_bg']};
            selection-color: {COLORS['selection_fg']};
        }}
        QLineEdit:disabled, QComboBox:disabled, QDateEdit:disabled {{
            background-color: {COLORS['disabled_bg']};
            color: {COLORS['disabled_text']};
            border-color: {COLORS['border']};
        }}
        QLineEdit:hover, QComboBox:hover, QDateEdit:hover {{
            border-color: {COLORS['text_light']};
        }}
        QLineEdit:focus, QComboBox:focus, QDateEdit:focus {{
            border: 1px solid {COLORS['border_focus']};
            border-bottom: 2px solid {COLORS['border_focus']};
            padding-bottom: {PAD_V - 1}px;
        }}
        QLineEdit[readOnly="true"] {{
            background-color: {COLORS['bg_alt']};
            border-color: {COLORS['border']};
        }}
        QComboBox::drop-down, QDateEdit::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 22px;
            border: none;
            background: transparent;
        }}
        QComboBox::drop-down:hover, QDateEdit::drop-down:hover {{
            background: {COLORS['bg_hover']};
        }}
        QComboBox::down-arrow, QDateEdit::down-arrow {{
            image: url({_chemin_fleche_svg("bas", COLORS['text_secondary'])});
            width: 10px;
            height: 10px;
            margin-right: 8px;
        }}
        QComboBox QLineEdit {{
            background-color: {COLORS['card_bg']};
            color: {COLORS['text_primary']};
            border: none;
            padding: 1px 2px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {COLORS['card_bg']};
            border: 1px solid {COLORS['border']};
            border-radius: 6px;
            outline: none;
            padding: 3px;
        }}
        QComboBox QAbstractItemView::item {{
            padding: 6px 10px;
            border-radius: 4px;
        }}
        QComboBox QAbstractItemView::item:hover {{
            background-color: {COLORS['bg_hover']};
        }}
        QComboBox QAbstractItemView::item:selected {{
            background-color: {COLORS['primary_soft']};
            color: {COLORS['text_primary']};
        }}
    """


def get_text_edit_style():
    """Style pour les zones de texte (QTextEdit)"""
    return f"""
        QTextEdit {{
            background-color: {COLORS['table_bg']};
            color: {COLORS['text_primary']};
            border: 1px solid {COLORS['border']};
            border-radius: 6px;
            font-family: 'Consolas', 'Courier New', monospace;
            font-size: 12px;
            padding: 4px;
        }}
        QTextEdit:disabled {{
            background-color: {COLORS['disabled_bg']};
            color: {COLORS['disabled_text']};
        }}
        /* Zones de texte brut (consoles, éditeurs) : même cadre que les champs.
           La police reste celle posée par chaque module. */
        QPlainTextEdit {{
            background-color: {COLORS['table_bg']};
            color: {COLORS['text_primary']};
            border: 1px solid {COLORS['border']};
            border-radius: {RADIUS_SM}px;
            padding: 4px;
            selection-background-color: {COLORS['selection_bg']};
            selection-color: {COLORS['selection_fg']};
        }}
        QTextEdit:focus, QPlainTextEdit:focus {{
            border-color: {COLORS['border_focus']};
        }}
    """


def get_list_widget_style():
    """Style pour les listes (QListWidget et QListView)"""
    return f"""
        QListWidget, QListView {{
            border: 1px solid {COLORS['border']};
            border-radius: 6px;
            background-color: {COLORS['card_bg']};
            padding: 3px;
            outline: none;
        }}
        QListWidget::item, QListView::item {{
            padding: 5px 8px;
            border-radius: 4px;
            margin: 1px 2px;
        }}
        QListWidget::item:selected, QListView::item:selected {{
            background-color: {COLORS['bg_selected']};
            color: {COLORS['text_primary']};
            border-left: 2px solid {COLORS['primary']};
        }}
        QListWidget::item:hover:!selected, QListView::item:hover:!selected {{
            background-color: {COLORS['bg_hover']};
        }}
    """


def get_table_style():
    """Style pour les tableaux (QTableWidget, QTreeWidget)"""
    return f"""
        QTableWidget, QTableView, QTreeWidget {{
            border: none;
            border-radius: 0px;
            background-color: {COLORS['bg']};
            alternate-background-color: {COLORS['bg']};
            gridline-color: transparent;
            outline: none;
        }}
        QTableWidget::item, QTableView::item, QTreeWidget::item {{
            padding: 7px 8px;
            border-bottom: 1px solid {COLORS['border_light']};
            color: {COLORS['text_primary']};
        }}
        QTableWidget::item:selected, QTableView::item:selected, QTreeWidget::item:selected {{
            background-color: {COLORS['bg_selected']};
            color: {COLORS['text_primary']};
        }}
        QTableWidget::item:hover:!selected, QTableView::item:hover:!selected,
        QTreeWidget::item:hover:!selected {{
            background-color: {COLORS['bg_hover']};
        }}
        QHeaderView::section {{
            background-color: {COLORS['bg']};
            padding: 8px 8px;
            border: none;
            border-bottom: 1px solid {COLORS['border']};
            font-size: 12px;
            font-weight: 600;
            font-family: {UI_FONT_STACK};
            color: {COLORS['text_secondary']};
            letter-spacing: 0.3px;
        }}
        QHeaderView::section:first {{
            border-left: none;
        }}
        QTableWidget QLineEdit, QTableView QLineEdit,
        QTableWidget QComboBox, QTableView QComboBox {{
            padding: 0px 6px;
            border: none;
            min-height: 0;
            margin: 0;
            background: {COLORS['bg']};
            font-size: 13px;
        }}
        QTableWidget QLineEdit {{
            padding-top: 0px;
            padding-bottom: 0px;
        }}

        /* Style pour les conteneurs en mode lecture seule */
        QFrame[readonly="true"] {{
            background-color: {COLORS['bg_alt']};
        }}
    """


def get_checkbox_style():
    """Style pour les cases à cocher (QCheckBox)"""
    return f"""
        QCheckBox {{
            spacing: 6px;
            color: {COLORS['text_primary']};
            font-size: 13px;
            font-family: {UI_FONT_STACK};
        }}
        QCheckBox::indicator {{
            width: 16px;
            height: 16px;
            border-radius: 4px;
            border: 1.5px solid {COLORS['text_light']};
            background-color: {COLORS['card_bg']};
        }}
        QCheckBox::indicator:hover {{
            border-color: {COLORS['primary']};
            background-color: {COLORS['bg_hover']};
        }}
        QCheckBox::indicator:checked {{
            background-color: {COLORS['primary']};
            border-color: {COLORS['primary']};
            image: url({_chemin_fleche_svg('coche', COLORS['on_primary'])});
        }}
        QCheckBox::indicator:checked:hover {{
            background-color: {COLORS['primary_hover']};
        }}
        QCheckBox:disabled {{
            color: {COLORS['disabled_text']};
        }}
        QCheckBox::indicator:disabled {{
            border-color: {COLORS['border']};
            background-color: {COLORS['disabled_bg']};
        }}
    """


def get_splitter_style():
    """Style pour les séparateurs (QSplitter)"""
    return f"""
        QSplitter::handle {{
            background-color: {COLORS['border_light']};
        }}
        QSplitter::handle:horizontal {{
            width: 2px;
        }}
        QSplitter::handle:vertical {{
            height: 2px;
        }}
    """


def get_status_label_style(status_type='info'):
    """Style pour les labels de statut"""
    color = COLORS.get(status_type, COLORS['info'])
    return f"""
        color: {color};
        font-size: 13px;
    """


def get_scrollbar_style():
    """Style pour les barres de défilement"""
    return f"""
        QScrollBar:vertical {{
            border: none;
            background: transparent;
            width: 10px;
            margin: 0px;
        }}
        QScrollBar::handle:vertical {{
            background: {COLORS['scrollbar']};
            min-height: 32px;
            border-radius: 3px;
            margin: 2px 2px 2px 2px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {COLORS['scrollbar_hover']};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
        }}

        QScrollBar:horizontal {{
            border: none;
            background: transparent;
            height: 10px;
            margin: 0px;
        }}
        QScrollBar::handle:horizontal {{
            background: {COLORS['scrollbar']};
            min-width: 32px;
            border-radius: 3px;
            margin: 2px 2px 2px 2px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {COLORS['scrollbar_hover']};
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
            background: transparent;
        }}
    """

def get_filter_tab_button_style(active: bool) -> str:
    """Style pour les boutons onglet de filtre dispositif (actif / inactif)."""
    if active:
        return f"""
            QPushButton {{
                background-color: {COLORS['primary']};
                color: {COLORS['on_primary']};
                border: 1px solid {COLORS['primary']};
                border-radius: {RADIUS_SM}px;
                padding: 5px 12px;
                font-size: 13px;
                font-family: {UI_FONT_STACK};
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {COLORS['primary_hover']};
            }}
        """
    else:
        return f"""
            QPushButton {{
                background-color: {COLORS['card_bg']};
                color: {COLORS['text_secondary']};
                border: 1px solid {COLORS['border']};
                border-radius: 5px;
                padding: 5px 12px;
                font-size: 13px;
                font-family: {UI_FONT_STACK};
            }}
            QPushButton:hover {{
                background-color: {COLORS['bg_hover']};
                border-color: {COLORS['primary']};
                color: {COLORS['primary']};
            }}
        """


def get_collapsible_section_toggle_style():
    """Style QToolButton pour les sections repliables (Big Brother et Dossier)."""
    return f"""
        QToolButton {{
            border: none;
            border-bottom: 2px solid {COLORS['primary']};
            background-color: {COLORS['collapsible_header_bg']};
            padding: 6px 8px;
            font-weight: 600;
            font-size: {FONT_PT_SM}px;
            color: {COLORS['primary']};
            text-align: left;
        }}
        QToolButton:hover {{
            background-color: {COLORS['bg_hover']};
        }}
    """


def get_tab_style():
    """Onglets à plat : plus de cadre gravé, actif souligné en accent.

    Garde-fou (`ui/helpers.DynamicTabWidget`) : aucune règle sur `QTabBar`
    lui-même — quand un appelant fait `tabBar().hide()`, rien ne doit réserver
    de hauteur fantôme. On ne stylise que `::pane` et `::tab`.
    """
    return f"""
        QTabWidget::pane {{
            border: none;
            border-top: 1px solid {COLORS['border']};
            top: -1px;
        }}
        QTabBar::tab {{
            background: transparent;
            color: {COLORS['text_secondary']};
            border: none;
            border-bottom: 2px solid transparent;
            padding: {PAD_V + 2}px {PAD_H}px;
            margin-right: 2px;
            font-family: {UI_FONT_STACK};
            font-size: {FONT_PT_SM}px;
            font-weight: 500;
        }}
        QTabBar::tab:hover {{
            color: {COLORS['text_primary']};
        }}
        QTabBar::tab:selected {{
            color: {COLORS['text_primary']};
            border-bottom: 2px solid {COLORS['primary']};
            font-weight: 600;
        }}
        QTabBar::tab:disabled {{
            color: {COLORS['disabled_text']};
        }}
        QTabBar:focus {{ border: none; outline: none; }}
    """


def get_groupbox_style():
    """QGroupBox en carte à plat (remplace le cadre gravé natif)."""
    return f"""
        QGroupBox {{
            background-color: {COLORS['card_bg']};
            border: 1px solid {COLORS['border']};
            border-radius: {RADIUS}px;
            margin-top: 22px;
            padding: {GAP + 2}px {PAD_H}px {PAD_H}px {PAD_H}px;
            font-family: {UI_FONT_STACK};
            font-size: {FONT_PT_SM}px;
        }}
        /* Titre posé AU-DESSUS de la carte (et non à cheval sur son bord,
           façon cadre gravé des années 2000). */
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 2px;
            top: 0px;
            padding: 0px 0px 4px 0px;
            color: {COLORS['text_secondary']};
            font-weight: 600;
        }}
    """


def get_dialog_style():
    """Fond des boîtes de dialogue (sinon fond gris système sous Fusion)."""
    return f"""
        QDialog {{
            background-color: {COLORS['bg']};
        }}
        QDialog QLabel {{
            font-family: {UI_FONT_STACK};
        }}
    """


def get_window_chrome_style():
    """Habille les zones encore laissées au rendu Windows/Fusion.

    La barre de menus fait ici office de barre de titre. Elle doit donc se lire
    comme une vraie partie de l'application, et non comme une bande grise posée
    au-dessus de l'interface.
    """
    return f"""
        QMenuBar {{
            background-color: {COLORS['sidebar_bg']};
            color: {COLORS['text_secondary']};
            border: none;
            border-bottom: 1px solid {COLORS['border']};
            padding: 3px 6px;
            font-family: {UI_FONT_STACK};
            font-size: {FONT_PT_SM}px;
        }}
        QMenuBar::item {{
            background: transparent;
            border-radius: {RADIUS_SM}px;
            padding: 6px 10px;
            margin: 1px;
        }}
        QMenuBar::item:selected {{
            background-color: {COLORS['sidebar_hover']};
            color: {COLORS['text_primary']};
        }}
        QMenuBar::item:pressed {{
            background-color: {COLORS['sidebar_active']};
            color: {COLORS['text_primary']};
        }}
        QStatusBar {{
            background-color: {COLORS['sidebar_bg']};
            color: {COLORS['text_secondary']};
            border-top: 1px solid {COLORS['border']};
        }}
        QStatusBar::item {{ border: none; }}
        QDockWidget::title {{
            background-color: {COLORS['bg_alt']};
            color: {COLORS['text_secondary']};
            border-bottom: 1px solid {COLORS['border']};
            padding: 6px 10px;
            font-weight: 600;
        }}
    """


def get_spinbox_style():
    """QSpinBox / QDoubleSpinBox : même champ que les autres saisies, avec deux
    boutons ± empilés à droite, assez grands pour être cliqués au pavé tactile."""
    return f"""
        QSpinBox, QDoubleSpinBox {{
            border: 1px solid {COLORS['border_hover']};
            border-radius: {RADIUS_SM}px;
            padding: {PAD_V}px 26px {PAD_V}px 10px;
            background-color: {COLORS['card_bg']};
            color: {COLORS['text_primary']};
            font-family: {UI_FONT_STACK};
            font-size: {FONT_PT_SM}px;
            selection-background-color: {COLORS['selection_bg']};
            selection-color: {COLORS['selection_fg']};
        }}
        QSpinBox:hover, QDoubleSpinBox:hover {{
            border-color: {COLORS['text_light']};
        }}
        QSpinBox:focus, QDoubleSpinBox:focus {{
            border: 1px solid {COLORS['border_focus']};
            border-bottom: 2px solid {COLORS['border_focus']};
            padding-bottom: {PAD_V - 1}px;
        }}
        QSpinBox:disabled, QDoubleSpinBox:disabled {{
            background-color: {COLORS['disabled_bg']};
            color: {COLORS['disabled_text']};
            border-color: {COLORS['border']};
        }}
        QSpinBox::up-button, QDoubleSpinBox::up-button {{
            subcontrol-origin: border;
            subcontrol-position: top right;
            width: 22px;
            margin: 2px 2px 0px 0px;
            border: none;
            border-top-right-radius: {RADIUS_SM - 2}px;
            background: transparent;
        }}
        QSpinBox::down-button, QDoubleSpinBox::down-button {{
            subcontrol-origin: border;
            subcontrol-position: bottom right;
            width: 22px;
            margin: 0px 2px 2px 0px;
            border: none;
            border-bottom-right-radius: {RADIUS_SM - 2}px;
            background: transparent;
        }}
        QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
        QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
            background: {COLORS['bg_hover']};
        }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
            image: url({_chemin_fleche_svg("haut", COLORS['text_secondary'])});
            width: 10px;
            height: 10px;
        }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
            image: url({_chemin_fleche_svg("bas", COLORS['text_secondary'])});
            width: 10px;
            height: 10px;
        }}
        QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled,
        QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled {{
            image: none;
        }}
    """


def get_progressbar_style():
    """Barre de progression fine (pilule), pourcentage écrit À CÔTÉ de la barre.

    Avant, le texte était centré SUR la barre : illisible dès que le remplissage
    passait dessous. `text-align: right` fait dessiner le texte à droite, hors de
    la rainure, dans la marge droite réservée ; une barre sans texte
    (setTextVisible(False)) récupère cette marge.
    """
    return f"""
        QProgressBar {{
            border: none;
            border-radius: 4px;
            background-color: {COLORS['bg_alt']};
            max-height: 8px;
            min-height: 8px;
            /* Marge droite = place du texte, dessiné hors de la rainure. */
            margin: 5px 44px 5px 0px;
            text-align: right;
            color: {COLORS['text_secondary']};
            font-size: 12px;
        }}
        QProgressBar[textVisible="false"] {{
            margin: 0px;
        }}
        QProgressBar::chunk {{
            border-radius: 4px;
            background-color: {COLORS['primary']};
        }}
    """


def get_radio_style():
    """QRadioButton aligné sur le style des cases à cocher."""
    return f"""
        QRadioButton {{
            spacing: 6px;
            color: {COLORS['text_primary']};
            font-size: {FONT_PT_SM}px;
            font-family: {UI_FONT_STACK};
        }}
        QRadioButton::indicator {{
            width: 16px;
            height: 16px;
            border-radius: 9px;
            border: 1.5px solid {COLORS['text_light']};
            background-color: {COLORS['card_bg']};
        }}
        QRadioButton::indicator:hover {{
            border-color: {COLORS['primary']};
            background-color: {COLORS['bg_hover']};
        }}
        /* Coché : disque d'accent avec un point central (dégradé radial à bords
           nets : un `border` épais donnait un carré épais sous Windows). */
        QRadioButton::indicator:checked {{
            border: 1.5px solid {COLORS['primary']};
            background-color: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
                stop:0 {COLORS['on_primary']}, stop:0.38 {COLORS['on_primary']},
                stop:0.42 {COLORS['primary']}, stop:1 {COLORS['primary']});
        }}
        QRadioButton:disabled {{
            color: {COLORS['disabled_text']};
        }}
        QRadioButton::indicator:disabled {{
            border-color: {COLORS['border']};
            background-color: {COLORS['disabled_bg']};
        }}
    """


def get_scrollarea_style():
    """QScrollArea sans cadre gravé — recopié inline dans plusieurs modules."""
    return """
        QScrollArea {
            border: none;
            background: transparent;
        }
    """


def get_menu_style():
    """Style pour les menus contextuels et menus de boutons (QMenu).

    Le coin arrondi n'apparaît QUE si le menu est une fenêtre sans cadre à fond
    transparent : sur Windows, un QMenu ordinaire est une popup native opaque et
    ses angles carrés recouvrent le `border-radius`. `_MenuArrondi` (installé par
    `appliquer_theme_application`) pose ce qu'il faut sur chaque QMenu ; la marge
    de 6 px ci-dessous réserve la place de l'ombre portée qu'il dessine.
    """
    return f"""
        QMenu {{
            background-color: {COLORS['card_bg']};
            border: 1px solid {COLORS['border']};
            border-radius: {RADIUS}px;
            padding: 6px;
            font-family: {UI_FONT_STACK};
            font-size: 13px;
        }}
        QMenu::item {{
            padding: 6px 26px 6px 14px;
            border-radius: {RADIUS_SM}px;
            margin: 1px 2px;
            color: {COLORS['text_primary']};
        }}
        QMenu::item:selected {{
            background-color: {COLORS['primary_soft']};
            color: {COLORS['text_primary']};
        }}
        QMenu::item:disabled {{
            color: {COLORS['disabled_text']};
        }}
        QMenu::separator {{
            height: 1px;
            background: {COLORS['border_light']};
            margin: 3px 6px;
        }}
    """


def get_tooltip_style():
    """Style global des info-bulles (QToolTip) — remplace le jaune système.

    Fond bleu GUSH + texte blanc, bordure et coins arrondis discrets. Le contenu
    des tooltips riches (cellules de tableau) est mis en page via
    format_tooltip_html() ; ce style ne gère que l'apparence de la boîte.
    """
    return f"""
        QToolTip {{
            background-color: {COLORS['card_bg']};
            color: {COLORS['text_primary']};
            border: 1px solid {COLORS['border']};
            border-radius: {RADIUS_SM}px;
            padding: 2px 2px;
            font-size: 13px;
            font-family: {UI_FONT_STACK};
        }}
    """


# ============================================================================
#                    STYLESHEET COMPLET POUR APPLICATION
# ============================================================================

def get_complete_stylesheet():
    """
    Retourne un stylesheet complet combinant tous les styles
    Utilisable pour une application entière
    """
    return f"""
        {get_main_window_style()}

        {get_card_frame_style()}

        {get_button_style()}

        {get_input_style()}

        {get_spinbox_style()}

        {get_text_edit_style()}

        {get_list_widget_style()}

        {get_table_style()}

        {get_checkbox_style()}

        {get_radio_style()}

        {get_splitter_style()}

        {get_scrollbar_style()}

        {get_scrollarea_style()}

        {get_tab_style()}

        {get_groupbox_style()}

        {get_progressbar_style()}

        {get_dialog_style()}

        {get_window_chrome_style()}

        {get_menu_style()}

        {get_tooltip_style()}
    """


# ============================================================================
#                           HELPER FUNCTIONS
# ============================================================================

def is_empty(value) -> bool:
    """True si la valeur est « vide » au sens large.

    Couvre : None, chaîne vide ou uniquement blanche, chaînes sentinelles
    ``'nan'`` / ``'none'`` (insensibles à la casse), float NaN, et toute
    collection (list/tuple/set/dict) sans élément. Reprise telle quelle de
    l'utilitaire GUSH d'origine (même sémantique) pour que `custom_widgets.py`
    se comporte à l'identique.
    """
    if value is None:
        return True

    # Float NaN : NaN != NaN, et math.isnan lève sur les non-float.
    if isinstance(value, float):
        return math.isnan(value)

    if isinstance(value, str):
        cleaned = value.strip().lower()
        return cleaned in ("", "nan", "none")

    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0

    return False


def format_tooltip_html(text, max_width: int = 600) -> str:
    """Met en forme un texte d'info-bulle pour une lecture facile.

    Le contenu est plafonné à `max_width` px : les lignes plus longues sont
    renvoyées à la ligne automatiquement, et les retours à la ligne existants
    (historique de commentaires) sont préservés. Les tooltips courts gardent leur
    largeur naturelle pour éviter une grande boîte à moitié vide.

    Retourne du HTML compris par QToolTip / le mécanisme d'info-bulle de Qt.
    """
    import html as _html

    text = str(text)
    width = max_width
    # Largeur naturelle de la ligne la plus longue, selon la police du tooltip.
    # Encapsulé dans un try : QFontMetrics nécessite une QApplication active
    # (toujours le cas au moment de l'affichage d'un tooltip).
    try:
        from PySide6.QtGui import QFontMetrics
        from PySide6.QtWidgets import QToolTip
        fm = QFontMetrics(QToolTip.font())
        natural = max(
            (fm.horizontalAdvance(line) for line in text.split("\n")),
            default=0,
        )
        width = min(natural + 8, max_width)  # +petite marge interne
    except Exception:
        width = max_width

    escaped = _html.escape(text).replace("\n", "<br>")
    # La largeur fixe de la cellule force le retour à la ligne de Qt.
    return (
        f'<table cellpadding="0" cellspacing="0"><tr>'
        f'<td width="{width}">{escaped}</td></tr></table>'
    )


def apply_button_style_to_widget(button, button_type='primary'):
    """
    Applique un style spécifique à un bouton

    Args:
        button: Le widget QPushButton
        button_type: 'primary', 'secondary', 'subtle', 'success', 'danger', 'warning',
            'reload', 'accent_alt'
    """
    styles = {
        'primary': get_button_style(),
        'secondary': get_secondary_button_style(),
        'subtle': get_subtle_button_style(),
        'success': get_success_button_style(),
        'danger': get_danger_button_style(),
        'warning': get_warning_button_style(),
        'reload': get_reload_button_style(),
        'accent_alt': get_accent_alt_button_style(),
    }

    style = styles.get(button_type, get_button_style())
    button.setStyleSheet(style)


def apply_title_style_to_label(label, title_type='main'):
    """
    Applique un style de titre à un QLabel

    Args:
        label: Le widget QLabel
        title_type: 'main', 'subtitle', 'section'
    """
    styles = {
        'main': get_title_style(),
        'subtitle': get_subtitle_style(),
        'section': get_section_title_style(),
    }

    style = styles.get(title_type, get_title_style())
    label.setStyleSheet(style)


def resource_path(relative_path):
    """Chemin absolu d'une ressource, robuste dev / PyInstaller / Nuitka.

    Extrait de `set_window_icon` pour être réutilisé (`ui/icones.py`, chargement
    des polices) : même logique de recherche partout.
    """
    # 1. Bundle PyInstaller (_MEIPASS) si présent
    if hasattr(sys, '_MEIPASS'):
        path_in_bundle = os.path.join(sys._MEIPASS, relative_path)
        if os.path.exists(path_in_bundle):
            return path_in_bundle

    # 2. À côté de l'exécutable (si frozen) ou du script (dev)
    if getattr(sys, 'frozen', False):
        base_path = os.path.dirname(sys.executable)
    else:
        base_path = os.path.abspath(os.path.dirname(__file__))

    return os.path.join(base_path, relative_path)


def _charger_polices_ui() -> tuple[list[str], list[str]]:
    """Enregistre les .ttf/.otf de `assets/fonts/`. Retourne deux listes de
    familles chargées (sans doublon) : la police de texte courant, puis la
    police d'affichage (fichiers dont le nom contient « Display », ex. la
    graisse Black réservée aux titres) — dans chaque liste, la première
    entrée est la famille retenue.

    La distinction se fait par le nom de fichier et non par l'ordre
    alphabétique : un ajout comme `Faune-Display_Black.ttf` triait avant
    `Faune-Text_Regular.ttf` et devenait, à tort, la police de TOUTE
    l'interface (page de titre chargée en graisse Black partout — corrigé le
    28/09/2026).

    Dossier ou fichiers absents = deux listes vides : l'appli retombe alors
    sur la pile de repli Segoe UI définie dans `UI_FONT_STACK`.
    """
    from PySide6.QtGui import QFontDatabase

    dossier = resource_path(os.path.join("assets", "fonts"))
    familles_texte: list[str] = []
    familles_display: list[str] = []
    if not os.path.isdir(dossier):
        return familles_texte, familles_display
    for nom in sorted(os.listdir(dossier)):
        if not nom.lower().endswith((".ttf", ".otf")):
            continue
        fid = QFontDatabase.addApplicationFont(os.path.join(dossier, nom))
        if fid == -1:
            continue
        cible = familles_display if "display" in nom.lower() else familles_texte
        for famille in QFontDatabase.applicationFontFamilies(fid):
            if famille not in cible:
                cible.append(famille)
    return familles_texte, familles_display


def _construire_palette():
    """QPalette dérivée de COLORS — Fusion s'en sert pour ce que la QSS ne cible pas."""
    from PySide6.QtGui import QColor, QPalette

    c = COLORS
    Role = QPalette.ColorRole
    pal = QPalette()
    pal.setColor(Role.Window, QColor(c['bg']))
    pal.setColor(Role.WindowText, QColor(c['text_primary']))
    pal.setColor(Role.Base, QColor(c['card_bg']))
    pal.setColor(Role.AlternateBase, QColor(c['bg_alt']))
    pal.setColor(Role.Text, QColor(c['text_primary']))
    pal.setColor(Role.Button, QColor(c['bg']))
    pal.setColor(Role.ButtonText, QColor(c['text_primary']))
    pal.setColor(Role.BrightText, QColor(c['danger']))
    pal.setColor(Role.Highlight, QColor(c['primary']))
    pal.setColor(Role.HighlightedText, QColor('#ffffff'))
    pal.setColor(Role.ToolTipBase, QColor(c['primary']))
    pal.setColor(Role.ToolTipText, QColor(c['bg']))
    pal.setColor(Role.PlaceholderText, QColor(c['text_light']))
    pal.setColor(Role.Link, QColor(c['primary_canard']))
    disabled = QPalette.ColorGroup.Disabled
    for role in (Role.WindowText, Role.Text, Role.ButtonText):
        pal.setColor(disabled, role, QColor(c['disabled_text']))
    return pal


def _installer_menus_arrondis(app) -> None:
    """Rend les coins arrondis des QMenu visibles sur Windows.

    Un QMenu est une fenêtre popup native opaque : ses angles carrés recouvrent
    le `border-radius` de la feuille de style. Sous Windows, l'ombre native peut
    en plus être composée dans une seconde surface rectangulaire blanche. Un
    filtre applicatif retire ces deux couches natives avant le premier affichage
    et laisse Qt peindre la popup sur une surface transparente.
    """
    from PySide6.QtCore import QEvent, QObject, QRectF, Qt
    from PySide6.QtGui import QPainterPath, QRegion
    from PySide6.QtWidgets import QMenu

    class _MenuArrondi(QObject):
        @staticmethod
        def _decouper_coins(menu) -> None:
            """Applique aussi une vraie forme de fenêtre, au-delà du QSS.

            `border-radius` arrondit le dessin Qt mais ne découpe pas toujours la
            surface native du popup. Le masque empêche donc Windows de composer
            le moindre pixel dans les quatre coins extérieurs.
            """
            if menu.width() <= 0 or menu.height() <= 0:
                return
            chemin = QPainterPath()
            chemin.addRoundedRect(
                QRectF(menu.rect()).adjusted(0, 0, -1, -1), RADIUS, RADIUS
            )
            menu.setMask(QRegion(chemin.toFillPolygon().toPolygon()))

        def eventFilter(self, obj, event):
            if isinstance(obj, QMenu) and event.type() == QEvent.Type.Polish:
                # `Polish` précède la création de la fenêtre native : c'est le
                # bon moment pour changer ses flags sans provoquer un hide/show.
                obj.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
                if sys.platform == "win32":
                    # L'ombre DWM d'un popup translucide garde parfois un fond
                    # blanc carré. La fine bordure QSS donne une séparation plus
                    # propre et stable que cette ombre dépendante de Windows.
                    obj.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
                obj.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                obj.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, False)
                obj.setAutoFillBackground(False)
            elif isinstance(obj, QMenu) and event.type() in (
                QEvent.Type.Show,
                QEvent.Type.Resize,
            ):
                self._decouper_coins(obj)
            return False

    filtre = _MenuArrondi(app)
    app.installEventFilter(filtre)
    # Référence gardée sur l'app : sans elle le filtre serait ramassé par le GC.
    app._menu_arrondi_filtre = filtre


def appliquer_theme_application(app) -> None:
    """Point d'entrée unique du thème : style Fusion, polices, palette, QSS.

    Appelé une fois par `main.py` à la place de `app.setStyleSheet(...)`. Fusion
    (au lieu du style natif Windows) supprime le chrome en relief et rend tous
    les widgets pilotables par la feuille de style.

    Deux polices, deux usages : `UI_FONT_STACK` (police de texte, aujourd'hui
    « Faune Text ») habille toute l'interface — c'est aussi ce que `app.setFont`
    pose comme police par défaut — et `UI_FONT_STACK_DISPLAY` (la graisse Black
    d'un fichier `*Display*`, si présent) ne sert qu'aux titres principaux
    (`get_title_style`) et au mot-symbole de la barre latérale. Sans police
    Display trouvée, `UI_FONT_STACK_DISPLAY` retombe simplement sur
    `UI_FONT_STACK` : jamais de graisse manquante affichée en police système
    alors que Faune Text est disponible. Dossier de polices vide → repli
    Segoe UI partout, sans autre changement.
    """
    from PySide6.QtGui import QFont

    app.setStyle("Fusion")
    familles_texte, familles_display = _charger_polices_ui()
    famille_texte = familles_texte[0] if familles_texte else None
    if famille_texte:
        globals()["UI_FONT_STACK"] = f"'{famille_texte}', {_REPLI_UI}"
        app.setFont(QFont(famille_texte, 11))
    else:
        app.setFont(QFont("Segoe UI", 11))
    if familles_display:
        repli = f"'{famille_texte}', {_REPLI_UI}" if famille_texte else _REPLI_UI
        globals()["UI_FONT_STACK_DISPLAY"] = f"'{familles_display[0]}', {repli}"
    else:
        globals()["UI_FONT_STACK_DISPLAY"] = globals()["UI_FONT_STACK"]
    app.setPalette(_construire_palette())
    app.setStyleSheet(get_complete_stylesheet())
    _installer_menus_arrondis(app)


def set_window_icon(window, icon_filename='icon.ico'):
    """
    Définit l'icône d'une fenêtre (favicon)

    Args:
        window: La fenêtre QMainWindow ou QWidget
        icon_filename: Nom du fichier d'icône (par défaut 'icon.ico')
    """
    from PySide6.QtGui import QIcon

    icon_path = resource_path(icon_filename)

    if os.path.exists(icon_path):
        window.setWindowIcon(QIcon(icon_path))
        return True
    
    print(f"Avertissement : Fichier d'icône introuvable à l'emplacement '{icon_path}'")
    return False
