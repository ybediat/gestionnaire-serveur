"""Logique pure du relooking 2026 : palette, navigation groupée, recherche, alertes."""

from core.docker_api import ContainerInfo
from common_styles import DARK_COLORS, LIGHT_COLORS
from modules.applications_v1 import ApplicationVue
from modules.dashboard import applications_a_signaler, fond_pastille
from common_styles import COLORS
from ui.main_window import chercher_pages, normaliser_recherche, ordre_navigation


def _luminance(hexa: str) -> float:
    """Luminance relative WCAG d'une couleur #rrggbb."""
    canaux = [int(hexa[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in canaux]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contraste(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_les_deux_palettes_ont_les_memes_cles():
    assert set(LIGHT_COLORS) == set(DARK_COLORS)


def test_texte_des_boutons_pleins_lisible_dans_les_deux_themes():
    # Régression : en sombre, le texte des boutons principaux reprenait la
    # couleur du fond (bleu nuit sur bleu canard).
    for palette in (LIGHT_COLORS, DARK_COLORS):
        assert _contraste(palette["primary"], palette["on_primary"]) >= 4.5
        for etat in ("success", "danger"):
            assert _contraste(palette[etat], palette["on_status"]) >= 4.5


def test_textes_lisibles_sur_les_surfaces():
    for palette in (LIGHT_COLORS, DARK_COLORS):
        for fond in ("card_bg", "bg", "sidebar_bg"):
            assert _contraste(palette["text_primary"], palette[fond]) >= 7
            assert _contraste(palette["text_secondary"], palette[fond]) >= 4.5


def test_ordre_navigation_regroupe_et_garde_les_inconnues():
    ids = ["dashboard", "logs", "console", "stockage", "apps",
           "sauvegardes", "postgres", "installation"]
    groupes = ordre_navigation(ids)
    assert [nom for nom, _ in groupes] == ["Superviser", "Agir", "Protéger", "Installer"]
    assert groupes[0][1] == ["dashboard", "logs"]
    # Page inconnue des groupes : en fin de « Agir ».
    assert groupes[1][1] == ["apps", "stockage", "console", "postgres"]
    # Toutes les pages présentes une et une seule fois.
    assert sorted(p for _, pids in groupes for p in pids) == sorted(ids)


def test_ordre_navigation_retire_les_groupes_vides():
    assert ordre_navigation(["dashboard"]) == [("Superviser", ["dashboard"])]


def test_normaliser_recherche_accents_casse_espaces():
    assert normaliser_recherche("  Santé SERVEUR ") == "sante serveur"


def test_chercher_pages_par_titre_puis_par_mot_cle():
    titres = {"sante": "Santé serveur", "sauvegardes": "Sauvegardes",
              "restauration": "Restauration", "securite": "Sécurité"}
    assert chercher_pages("sante", titres) == ["sante"]
    assert chercher_pages("SÉCU", titres) == ["securite"]
    # « backup » n'est dans aucun titre : trouvé par mot-clé.
    assert chercher_pages("backup", titres) == ["sauvegardes", "restauration"]
    assert chercher_pages("   ", titres) == []


def _conteneur(nom, *, running=True, health=""):
    return ContainerInfo(
        name=nom, image="exemple:1", state="running" if running else "exited",
        status_text="", ports="", mounts="", running=running, stack="s",
        service=nom, compose_file="", compose_dir="", health=health,
    )


def test_applications_a_signaler_pire_d_abord():
    applis = [
        ApplicationVue("a", "Partielle", (_conteneur("w"), _conteneur("c", running=False))),
        ApplicationVue("b", "Malade", (_conteneur("x", health="unhealthy"),)),
        ApplicationVue("c", "Arrêtée", (_conteneur("y", running=False),)),
        ApplicationVue("d", "Saine", (_conteneur("z"),)),
    ]
    signalees = applications_a_signaler(applis)
    assert [nom for nom, _ in signalees] == ["Malade", "Partielle"]
    assert signalees[1][1] == "tourne à moitié : 1 conteneur sur 2"


def test_fond_pastille_suit_la_couleur_d_etat():
    assert fond_pastille(COLORS["danger"]) == COLORS["danger_soft"]
    assert fond_pastille(COLORS["text_light"]) == COLORS["bg_alt"]


def test_horodatage_glances_affiche_en_jj_mm_aaaa():
    from modules.dashboard import horodatage_fr
    assert horodatage_fr("2026-09-27T09:10:05") == "27/09/2026 09:10:05"
    assert horodatage_fr("illisible") == "illisible"


def test_bandeau_verdict_a_un_fond_doux_pour_chaque_niveau_colore():
    # Chaque niveau coloré (hors « info », gris) a son fond teinté : sinon le
    # bandeau retomberait sur le gris neutre et perdrait son sens.
    from ui.helpers import _FONDS_DOUX, _VERDICT_COLORS
    for niveau, couleur in _VERDICT_COLORS.items():
        if niveau != "info":
            assert couleur in _FONDS_DOUX, niveau


def test_mode_theme_normalise_et_palette_choisie():
    from common_styles import normaliser_mode_theme, palette_du_mode
    assert normaliser_mode_theme(" Système ") == "systeme"
    assert normaliser_mode_theme("SOMBRE") == "sombre"
    assert normaliser_mode_theme("violet") == "systeme"
    assert normaliser_mode_theme(None) == "systeme"
    assert palette_du_mode("clair", systeme_sombre=True) is LIGHT_COLORS
    assert palette_du_mode("sombre", systeme_sombre=False) is DARK_COLORS
    assert palette_du_mode("systeme", systeme_sombre=True) is DARK_COLORS


def test_choisir_theme_remplit_colors_en_place():
    import common_styles
    reference = common_styles.COLORS
    try:
        common_styles.choisir_theme("sombre")
        assert common_styles.COLORS is reference          # même objet : imports à jour
        assert reference["bg"] == DARK_COLORS["bg"]
        assert DARK_COLORS["bg"] != LIGHT_COLORS["bg"]    # les palettes source intactes
        common_styles.choisir_theme("clair")
        assert reference["bg"] == LIGHT_COLORS["bg"]
    finally:
        common_styles.choisir_theme("systeme")
