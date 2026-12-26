"""parcours/ — registre des parcours de l'assistant d'installation (brique 12).

Même philosophie que `MODULE_IDS` (pages) : `PARCOURS_IDS` liste les identifiants
attendus. Chaque `parcours/<id>.py` est un fichier **autonome** exposant :

    def get_parcours() -> core.parcours.Parcours
    FAKE_ETAT:   list[tuple[str, str]]   # (regex commande d'action, marqueur posé si succès)
    FAKE_CHECKS: list[tuple[str, str]]   # (regex check/condition, marqueur requis pour exit 0)

Le chargement (`core.parcours.charger_parcours`) est tolérant : un fichier absent
ou en erreur est ignoré silencieusement. On peut donc ajouter un parcours (briques
13/14, contributions) sans toucher au moteur.
"""
from __future__ import annotations


PARCOURS_IDS = [
    # Catégorie « installation »
    "base_saine", "docker_apps", "acces_services", "catalogue", "postgresql",
     "tor_relais", "heberger_proches", "arr_stack", "bases_de_donnees",
    "sauvegarde_distante", "coffre_hors_site", "demo",
    # Catégorie « usage » — fiches d'usage (brique 25)
    "usage_npm", "usage_pangolin", "usage_box", "usage_nextcloud", "usage_uptime_kuma",
    "usage_dockge", "usage_compose_internet", "reprise_sinistre", "perte_du_pc",
]

# Familles de la bibliothèque des parcours (page Installation & guides, écran
# d'accueil refait le 24/12/2026). Une donnée, pas du code de page : la page ne
# connaît aucun identifiant. Ordre = ordre d'affichage. Les fiches d'usage
# (catégorie « usage ») forment leur propre famille sans figurer ici, et un
# parcours d'installation absent de cette table va dans « Ajouter des services »
# (voir `core.bibliotheque_parcours.famille_du_parcours`).
FAMILLES_PARCOURS = {
    # Le chemin conseillé, dans l'ordre : une base saine, Docker, l'accès.
    "monter": ("base_saine", "docker_apps", "acces_services"),
    "ajouter": (
        "catalogue", "arr_stack", "postgresql", "bases_de_donnees",
        "heberger_proches", "tor_relais",
    ),
    "proteger": ("sauvegarde_distante", "coffre_hors_site"),
}

# Rayons du catalogue de logiciels, dans l'ordre d'affichage. Un logiciel dit
# lui-même son rayon (`Logiciel.rayon`) : un nom absent d'ici crée quand même son
# rayon, placé à la fin, juste avant « Autres ». Il n'y a donc rien à écrire ici
# pour ajouter un rayon, seulement pour choisir sa place.
RAYONS = (
    "Fichiers et cloud", "Documents et écriture", "Films et musique", "Entre proches",
    "Site web et newsletters", "Outils du serveur", "Bases de données",
    "Outils pour les bases",
)
