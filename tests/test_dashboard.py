"""Logique pure de la vue rapide du tableau de bord."""

from collections import deque
from types import SimpleNamespace

from core.docker_api import ContainerInfo, ContainerStats
from modules.applications_v1 import ApplicationVue
from modules.dashboard import (
    DashboardPage,
    applications_a_signaler,
    _memoire_en_octets,
    cartes_a_reconstruire,
    cartes_a_retirer_et_creer,
    couleur_application,
    resume_ressources,
    textes_carte,
    web_port_candidates,
    web_scheme,
)
from common_styles import COLORS
from modules.stockage_disques import lectures_disques_actionnables


def _conteneur(nom, *, running=True, state="running", health="", service="web"):
    return ContainerInfo(
        name=nom,
        image="exemple:1",
        state=state,
        status_text="Up 1 hour" if running else "Exited",
        ports="",
        mounts="",
        running=running,
        stack="outil",
        service=service,
        compose_file="",
        compose_dir="",
        health=health,
    )


def _application(*conteneurs):
    return ApplicationVue("stack:outil", "Outil", tuple(conteneurs))


def test_resume_ressources_cumule_cpu_et_memoire_des_conteneurs():
    application = _application(_conteneur("web"), _conteneur("db"))
    stats = {
        "web": ContainerStats("web", 1.25, "512MiB", 10.0),
        "db": ContainerStats("db", 0.75, "1GiB", 20.0),
    }

    assert resume_ressources(application, stats) == ("2.0 %", "1.5 GiB")


def test_resume_ressources_reste_lisible_sans_statistiques():
    assert resume_ressources(_application(_conteneur("web")), {}) == ("—", "—")


def test_memoire_accepte_les_tera_octets_decimaux():
    assert _memoire_en_octets("1.5TB") == 1.5 * 1000**4


def test_schema_web_reconnait_un_port_tls_cote_hote_ou_conteneur():
    assert web_scheme(443, 80) == "https"
    assert web_scheme(10443, 8443) == "https"
    assert web_scheme(8080, 80) == "http"


def test_ports_de_base_de_donnees_ne_sont_pas_proposes_comme_web():
    assert web_port_candidates([(5432, 5432), (8080, 80), (16379, 6379)]) == [
        (8080, 80)
    ]


def test_actions_disques_exigent_racine_systeme_et_fstab_valides():
    ok = SimpleNamespace(exit_code=0)
    echec = SimpleNamespace(exit_code=1)

    assert lectures_disques_actionnables(
        {"racine": ok, "fstab": ok}, "/dev/sda2", "sda"
    )
    assert not lectures_disques_actionnables(
        {"racine": echec, "fstab": ok}, "", None
    )
    assert not lectures_disques_actionnables(
        {"racine": ok, "fstab": echec}, "/dev/sda2", "sda"
    )


def test_couleur_application_distingue_arret_partiel_et_sante():
    assert couleur_application(_application(_conteneur("off", running=False))) == COLORS[
        "text_light"
    ]
    assert couleur_application(
        _application(_conteneur("web"), _conteneur("db", running=False))
    ) == COLORS["warning"]
    assert couleur_application(
        _application(_conteneur("web", health="unhealthy"))
    ) == COLORS["danger"]
    assert couleur_application(_application(_conteneur("web"))) == COLORS["success"]


def test_double_clic_ouvre_la_fiche_application_v1():
    appels = []
    selections = []
    faux_dashboard = SimpleNamespace(
        _services=SimpleNamespace(
            open_page=lambda *args, **kwargs: appels.append((args, kwargs))
        ),
        _selectionner_application=selections.append,
    )

    DashboardPage._ouvrir_fiche_application(faux_dashboard, "stack:outil")

    assert selections == ["stack:outil"]
    assert appels == [
        (
            ("apps",),
            {"onglet": "applications_v1", "application_id": "stack:outil"},
        )
    ]


class _BoutonFactice:
    def __init__(self):
        self.enabled = None

    def setEnabled(self, enabled):
        self.enabled = enabled

    def setToolTip(self, _texte):
        pass


def test_sonde_en_cours_ne_desactive_pas_les_actions_utilisateur():
    application = _application(_conteneur("web"))
    boutons = [_BoutonFactice() for _ in range(6)]
    page = SimpleNamespace(
        _busy=True,
        _selected_application=lambda: application,
        _start_btn=boutons[0],
        _stop_btn=boutons[1],
        _restart_btn=boutons[2],
        _logs_btn=boutons[3],
        _open_web_btn=boutons[4],
        _stop_tunnel_btn=boutons[5],
        _tunnel_actif=lambda _nom: False,
        _ssh=SimpleNamespace(get_active_tunnel_port=lambda _nom: None),
    )

    DashboardPage._update_actions_enabled(page)

    assert page._stop_btn.enabled is True
    assert page._restart_btn.enabled is True
    assert page._logs_btn.enabled is True


def test_actions_utilisateur_executees_sequentiellement():
    appels = []
    callbacks = []
    rafraichissements = []
    ssh = SimpleNamespace(
        run_async=lambda cmd, callback: (appels.append(cmd), callbacks.append(callback))
    )
    page = SimpleNamespace(
        _action_running=False,
        _action_queue=deque([
            ("docker start web", "Démarrer", "Outil"),
            ("docker restart web", "Redémarrer", "Outil"),
        ]),
        _ssh=ssh,
        _refresh_after_actions=lambda: rafraichissements.append(True),
    )
    page._run_next_action = lambda: DashboardPage._run_next_action(page)

    page._run_next_action()
    assert appels == ["docker start web"]

    callbacks.pop(0)(SimpleNamespace(exit_code=0, stderr=""))
    assert appels == ["docker start web", "docker restart web"]
    assert not rafraichissements

    callbacks.pop(0)(SimpleNamespace(exit_code=0, stderr=""))
    assert rafraichissements == [True]


def test_action_terminee_sur_ancienne_session_ne_lance_pas_la_suivante():
    appels = []
    callbacks = []
    page = SimpleNamespace(
        _session_generation=1,
        _action_running=False,
        _action_queue=deque([
            ("docker stop web", "Arrêter", "Outil"),
            ("docker start web", "Démarrer", "Outil"),
        ]),
        _ssh=SimpleNamespace(
            run_async=lambda cmd, callback: (
                appels.append(cmd), callbacks.append(callback)
            )
        ),
        _refresh_after_actions=lambda: None,
    )
    page._run_next_action = lambda: DashboardPage._run_next_action(page)

    page._run_next_action()
    page._session_generation = 2
    page._action_queue.clear()
    page._action_running = False
    callbacks.pop()(SimpleNamespace(exit_code=0, stderr=""))

    assert appels == ["docker stop web"]


def test_fin_de_cycle_attend_toutes_les_lectures():
    terminees = []
    page = SimpleNamespace(
        _refresh_generation=4,
        _refresh_pending={"stats", "volumes"},
        _busy=True,
        _run_deferred_refresh=lambda: terminees.append(True),
    )

    DashboardPage._finish_refresh_part(page, 4, "stats")
    assert page._busy is True
    assert not terminees

    DashboardPage._finish_refresh_part(page, 4, "volumes")
    assert page._busy is False
    assert terminees == [True]


def test_callback_ancien_ne_termine_pas_le_cycle_courant():
    page = SimpleNamespace(
        _refresh_generation=5,
        _refresh_pending={"stats"},
        _busy=True,
        _run_deferred_refresh=lambda: None,
    )

    DashboardPage._finish_refresh_part(page, 4, "stats")

    assert page._refresh_pending == {"stats"}
    assert page._busy is True


# --- Cartes d'applications : mise à jour sur place, pas de clignotement ------

def test_cartes_gardees_si_la_liste_des_applications_ne_change_pas():
    # Mêmes applications dans le même ordre : on met seulement à jour.
    assert cartes_a_reconstruire(["stack:a", "stack:b"], ["stack:a", "stack:b"]) is False


def test_cartes_reconstruites_si_ajout_retrait_ou_nouvel_ordre():
    assert cartes_a_reconstruire(["stack:a"], ["stack:a", "stack:b"]) is True
    assert cartes_a_reconstruire(["stack:a", "stack:b"], ["stack:a"]) is True
    assert cartes_a_reconstruire(["stack:a", "stack:b"], ["stack:b", "stack:a"]) is True
    assert cartes_a_reconstruire([], ["stack:a"]) is True


def test_textes_carte_suivent_les_donnees():
    application = _application(_conteneur("web"), _conteneur("db", service="db"))
    sans_stats = textes_carte(application, {})
    assert sans_stats["titre"] == "Outil"
    assert sans_stats["statut"].endswith("· 2/2")
    assert sans_stats["detail"] == "web, db"

    stats = {
        "web": ContainerStats("web", 1.25, "512MiB", 10.0),
        "db": ContainerStats("db", 0.75, "1GiB", 20.0),
    }
    avec_stats = textes_carte(application, stats)
    # Les relevés changent les ressources, pas le reste de la carte.
    assert avec_stats["ressources"] != sans_stats["ressources"]
    assert avec_stats["statut"] == sans_stats["statut"]


def test_textes_carte_conteneur_qui_redemarre():
    application = _application(_conteneur("web", state="restarting"))
    assert textes_carte(application, {})["statut"].startswith("Redémarre")


def test_carte_deplacee_ni_detruite_ni_recreee():
    # Une application arrêtée descend dans le tri : sa carte change de place,
    # elle n'est ni détruite ni recréée (pas de clignotement).
    assert cartes_a_retirer_et_creer(["stack:a", "stack:b"], ["stack:b", "stack:a"]) == ([], [])


def test_cartes_retirees_et_creees_seulement_pour_les_applications_concernees():
    assert cartes_a_retirer_et_creer(
        ["stack:a", "stack:b", "stack:c"], ["stack:c", "stack:d", "stack:a"]
    ) == (["stack:b"], ["stack:d"])
    # Déconnexion : tout part, rien n'est créé.
    assert cartes_a_retirer_et_creer(["stack:a"], []) == (["stack:a"], [])


def test_textes_carte_couleur_suit_l_etat():
    active = textes_carte(_application(_conteneur("web")), {})
    arretee = textes_carte(
        _application(_conteneur("web", running=False, state="exited")), {}
    )
    assert active["couleur"] == COLORS["success"]
    assert arretee["couleur"] != active["couleur"]
    assert arretee["statut"] == "Arrêtée · 0/1"


def test_textes_carte_conteneur_qui_demarre():
    application = _application(_conteneur("web", health="starting"))
    assert textes_carte(application, {})["statut"] == "Démarre · 1/1"


# ------------------------------- collecteur Glances arrêté exprès (14/12/2026)
def test_collecteur_glances_arrete_ne_signale_pas_glances():
    """Couper « Garder l'historique sur le serveur » arrête `glances_historique` :
    Glances ne doit ni passer en orange, ni « tourner à moitié »."""
    application = _application(
        _conteneur("glances"),
        _conteneur("glances_historique", running=False, state="exited"),
    )
    assert couleur_application(application) == COLORS["success"]
    assert applications_a_signaler([application]) == []
    assert textes_carte(application, {})["statut"] == "Active · 1/1"


def test_collecteur_glances_qui_redemarre_reste_signale():
    # Seul l'arrêt (`exited`) est toléré : un collecteur en boucle se voit.
    application = _application(
        _conteneur("glances"),
        _conteneur("glances_historique", running=False, state="restarting"),
    )
    assert couleur_application(application) == COLORS["warning"]
    assert applications_a_signaler([application])


def test_autre_conteneur_arrete_reste_signale():
    # L'exception vaut pour le seul collecteur, pas pour une stack ordinaire.
    application = _application(
        _conteneur("web"), _conteneur("db", running=False, state="exited")
    )
    assert couleur_application(application) == COLORS["warning"]
    assert applications_a_signaler([application]) == [
        ("Outil", "tourne à moitié : 1 conteneur sur 2")
    ]
