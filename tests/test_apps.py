"""Tests de la brique 38 (Page App' unifiée).

Couvre la preuve d'absence de Postgres et la logique de redirection d'onglet (alias `set_params` + alias des
identifiants historiques dans `main_window`). L'assemblage des trois sous-pages
en widgets est aussi validé ici, hors écran, pour couvrir la synchronisation du
sélecteur visible avec le `QTabWidget` natif.

Importer `modules.apps` charge PySide6 mais n'instancie aucun widget.
"""
import os
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

from modules.apps import (
    _ALIAS_ONGLETS,
    _DUREE_CACHE_S,
    AppsPage,
    postgres_absente,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


# -------------------------------------------------------- postgres_absente
def test_postgres_absente_confirmee():
    ligne = (
        '{"Image":"nginx:latest","Names":"npm-app-1",'
        '"Labels":"com.docker.compose.project=npm","State":"running",'
        '"Status":"Up 2 weeks"}'
    )
    assert postgres_absente(ligne, "postgres")


def test_postgres_absente_faux_si_a_l_arret():
    # Un cluster présent mais éteint reste installé : l'onglet reste utile
    # pour le redémarrer.
    ligne = (
        '{"Image":"postgres:16-alpine","Names":"postgres-db-1",'
        '"Labels":"com.docker.compose.project=postgres","State":"exited",'
        '"Status":"Exited (0) 2 hours ago"}'
    )
    assert not postgres_absente(ligne, "postgres-db-1")


def test_postgres_absente_vrai_si_docker_ps_reussi_est_vide():
    assert postgres_absente("", "postgres")


def test_postgres_absente_faux_si_lecture_en_echec():
    assert not postgres_absente(None, "postgres")


def test_postgres_absente_faux_si_nom_non_configure():
    # Pas de nom connu = pas de preuve possible → onglet visible.
    assert not postgres_absente('{"Image":"nginx:latest","Names":"npm-app-1"}', "")


def test_postgres_absente_vrai_si_seul_conteneur_appartient_a_une_autre_appli():
    # Un postgres présent mais sous un autre nom (base de Paperless) ne
    # sauve pas « le » Postgres configuré : il reste absent.
    ligne = (
        '{"Image":"postgres:16-alpine","Names":"paperless-db-1",'
        '"Labels":"com.docker.compose.project=paperless","State":"running",'
        '"Status":"Up 2 weeks"}'
    )
    assert postgres_absente(ligne, "postgres")


# ----------------------------------------------------- cache de la lecture
def test_valeur_en_cache_fraiche():
    cache = ("x", time.monotonic())
    assert AppsPage._valeur_en_cache(cache) == cache


def test_valeur_en_cache_perimee():
    cache = ("x", time.monotonic() - _DUREE_CACHE_S - 1)
    assert AppsPage._valeur_en_cache(cache) is None


def test_valeur_en_cache_absente():
    assert AppsPage._valeur_en_cache(None) is None


# ------------------------------------------------------- alias de navigation
def test_alias_onglet_mes_services():
    # set_params tolère `mes_services` comme alias de l'onglet `services`.
    assert _ALIAS_ONGLETS["mes_services"] == "services"


def test_alias_open_page_historiques():
    # main_window redirige les identifiants historiques vers l'onglet App'.
    from ui.main_window import MainWindow

    alias = MainWindow._ALIAS_APPS
    assert alias["nextcloud"] == "applications_v1"
    assert alias["postgres"] == "postgres"
    assert alias["services"] == "services"


# --------------------------------------------------------- assemblage Qt réel
class _SignalSsh(QObject):
    state_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.connecte = False
        self.appels = []

    def is_connected(self):
        return self.connecte

    def run_async(self, commande, callback, **_kwargs):
        self.appels.append((commande, callback))


class _Config(dict):
    def __init__(self, path):
        super().__init__(nextcloud_container="nextcloud", postgres_container="postgres")
        self.path = str(path)


@pytest.fixture
def page_apps(monkeypatch, tmp_path, qapp):
    import modules.apps as apps

    pages = []

    def module_factice():
        def factory(_services):
            page = QWidget()
            page.refresh = lambda: None
            page.params_recus = []
            page.set_params = lambda **params: page.params_recus.append(params)
            pages.append(page)
            return page

        return SimpleNamespace(get_page=lambda: SimpleNamespace(factory=factory))

    monkeypatch.setattr(
        apps,
        "_ONGLETS",
        tuple((nom, titre, module_factice()) for nom, titre in (
            ("applications_v1", "Applications"),
            ("postgres", "Postgres"),
            ("services", "Mes services"),
        )),
    )
    ssh = _SignalSsh()
    services = SimpleNamespace(ssh=ssh, config=_Config(tmp_path / "config.json"))
    page = AppsPage(services)
    yield page, ssh
    page.close()
    page.deleteLater()
    qapp.processEvents()


def test_assemblage_et_set_params(page_apps):
    page, _ssh = page_apps
    assert page._tabs.count() == 3
    page.set_params(onglet="applications_v1", application_id="stack:nextcloud")
    assert page._tabs.currentWidget().params_recus == [
        {"application_id": "stack:nextcloud"}
    ]
    page.set_params(onglet="postgres")
    assert page._tabs.currentIndex() == 1
    page.set_params(onglet="mes_services")
    assert page._tabs.currentIndex() == 2
    page.set_params(onglet="services", service_id="outil")
    assert page._tabs.currentWidget().params_recus == [{"service_id": "outil"}]


def test_onglet_absent_masque_aussi_le_segment_et_ne_se_selectionne_plus(page_apps):
    page, _ssh = page_apps
    page._maj_visibilite_onglet("postgres", True)
    assert not page._tabs.isTabVisible(1)
    assert page._onglets_switch._buttons[1].isHidden()
    index_visible = page._tabs.currentIndex()
    page._onglets_switch._on_clicked(1)
    page.set_params(onglet="postgres")
    assert page._tabs.currentIndex() == index_visible


def test_reconnexion_relit_docker_ps_si_visible(page_apps, qapp):
    page, ssh = page_apps
    page.show()
    qapp.processEvents()
    assert ssh.appels == []
    ssh.connecte = True
    ssh.state_changed.emit("connecté")
    assert len(ssh.appels) == 1


def test_un_ancien_retour_async_est_ignore(page_apps):
    from core.ssh import CommandResult

    page, ssh = page_apps
    ssh.connecte = True
    page.refresh()
    ancien = ssh.appels[-1][1]
    page.refresh()
    nouveau = ssh.appels[-1][1]
    nouveau(CommandResult(0, '{"Image":"postgres:17","Names":"postgres","State":"running"}', "", 0.1))
    ancien(CommandResult(1, "", "erreur", 0.1))
    assert page._cache_postgres[0] is not None


def test_envoi_depuis_une_application_montre_l_onglet_postgres_masque(page_apps):
    """Le bouton de la fiche doit toujours aboutir, même si le conteneur des
    réglages est absent (la base d'une appli porte souvent un autre nom)."""
    page, ssh = page_apps
    page._maj_visibilite_onglet("postgres", True)
    assert not page._tabs.isTabVisible(1)

    page.set_params(onglet="postgres", conteneur="paperless-db")
    assert page._tabs.isTabVisible(1)
    assert page._tabs.currentIndex() == 1
    assert page._tabs.currentWidget().params_recus == [{"conteneur": "paperless-db"}]

    # Une lecture qui « prouve » l'absence ne le recache pas sous ses yeux…
    page._maj_visibilite_onglet("postgres", True)
    assert page._tabs.isTabVisible(1)
    # … jusqu'à la déconnexion.
    ssh.state_changed.emit("déconnecté")
    page._maj_visibilite_onglet("postgres", True)
    assert not page._tabs.isTabVisible(1)


def test_postgres_metier_reconnu_meme_sans_reglage():
    """Le parcours crée `postgres-metier` : son nom est connu d'avance."""
    ligne = '{"Image":"postgres:17","Names":"postgres-metier","State":"running"}'
    assert not postgres_absente(ligne, "postgres")
    # … mais son absence, sans réglage, ne prouve toujours rien.
    assert not postgres_absente('{"Image":"nginx","Names":"web"}', "")


def test_f5_rafraichit_aussi_l_onglet_affiche(page_apps, qapp):
    page, _ssh = page_apps
    appels = []
    page._tabs.currentWidget().refresh = lambda: appels.append("onglet")
    page.refresh()
    assert appels == []           # page cachée (préchargement) : lecture seule
    page.show()
    qapp.processEvents()
    page.refresh()
    assert appels == ["onglet"]


def test_changer_d_onglet_ne_rafraichit_pas_deux_fois(page_apps, qapp):
    """Le `showEvent` de la page suffit : plus de second appel à `refresh`."""
    page, _ssh = page_apps
    page.show()
    qapp.processEvents()
    appels = []
    page._tabs.widget(2).refresh = lambda: appels.append("services")
    page._tabs.setCurrentIndex(2)
    assert appels == []
