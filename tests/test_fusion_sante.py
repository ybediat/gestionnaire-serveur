"""Fusion de Santé serveur dans le Tableau de bord — logique pure, sans widgets."""
from modules.sante import duree_allumage, taille_df_fr, trier_alertes


def test_trier_alertes_danger_d_abord_et_ok_ignore():
    alertes = {
        "ram": ("warning", "Mémoire vive utilisée à 85 %", "vue"),
        "disque:/": ("danger", "Disque / plein à 96 %", "stockage"),
        "smart:sda": ("ok", "sda en bon état", "stockage"),
        "bizarre": ("inconnu", "ne doit pas sortir", "vue"),
    }
    assert trier_alertes(alertes) == [
        ("danger", "Disque / plein à 96 %", "stockage"),
        ("warning", "Mémoire vive utilisée à 85 %", "vue"),
    ]
    assert trier_alertes({}) == []


def test_duree_allumage_formats_uptime():
    assert duree_allumage(
        " 14:32:01 up 5 days,  3:12,  2 users,  load average: 0.1, 0.2, 0.3"
    ) == "5 jours, 3 h 12"
    assert duree_allumage("10:00:00 up 1 day, 12 min,  1 user,  load average: 0") == "1 jour, 12 min"
    assert duree_allumage("10:00:00 up 2:05,  load average: 0.00") == "2 h 05"
    assert duree_allumage("n'importe quoi") == ""
    assert duree_allumage(None) == ""


def test_taille_df_fr_unites_francaises_et_lecture_normalisee():
    assert taille_df_fr("234G") == "234 Go"
    assert taille_df_fr("1.2G") == "1,2 Go"
    assert taille_df_fr(" 511M ") == "511 Mo"
    assert taille_df_fr("3.5t") == "3,5 To"
    assert taille_df_fr("12GiB") == "12 Go"
    assert taille_df_fr("0") == "0 o"
    assert taille_df_fr("") == "—"
    assert taille_df_fr("bizarre") == "bizarre"
