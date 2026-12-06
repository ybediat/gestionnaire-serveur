"""modules/apps.py — page « App' » unifiée (brique 38).

Trois entrées de la barre latérale — « Nextcloud », « Postgres » et « Mes
services » — parlaient toutes du même sujet : les logiciels et bases de données
hébergés sur le serveur. Elles étaient découpées selon l'ordre de construction
des briques (03, 21, 07) et non selon l'intention de l'utilisateur. Pour un
logiciel pédagogique : une entrée = un sujet.

Cette page les réunit en UNE seule entrée, sans bandeau d'état (Nextcloud et
Postgres ne sont plus que deux options parmi d'autres : la place revient aux
vues elles-mêmes) :

  * « Applications »   → vue orientée applications Docker (modules.applications_v1)
  * Nextcloud           → intégré dans la fiche de l'application détectée
  * « Postgres »       → page de la brique 21 (modules.postgres)
  * « Mes services »   → page de la brique 07 (modules.services)

Les trois modules **ne bougent pas** : leurs pages, testées et éprouvées, sont
simplement montées comme onglets.

L'ancienne page Nextcloud est maintenant intégrée à la fiche de l'application
dans « Applications » : elle remplace les commandes personnalisées lorsque la
stack Nextcloud est sélectionnée. L'onglet Postgres se masque quand la lecture SSH
prouve son absence — sauf s'il vient d'être ouvert depuis la fiche d'une
application qui contient un Postgres (bouton « Gérer dans l'onglet Postgres »,
seul accès à cette gestion depuis « Applications ») ; « Mes services » reste
toujours affiché.

La preuve d'absence de Postgres identifie le conteneur par NOM
(`postgres_container` des réglages, plus `postgres-metier` créé par le
parcours) — jamais par image : un `postgres:*` appartenant à une autre appli
(Paperless, par exemple) ne doit pas faire passer « Postgres » pour actif.

La seule lecture de la page (`docker ps`, pour la preuve d'absence de Postgres)
est mise en cache quelques minutes (`_DUREE_CACHE_S`) : la page se relit à
chaque fois qu'elle redevient visible, et sans cache un simple aller-retour
entre onglets rejouerait la commande. F5 (`refresh()`) ignore le cache et
force une lecture immédiate, puis rafraîchit aussi l'onglet affiché.
Changer d'onglet ne relance rien de plus : chaque page se relit déjà dans son
`showEvent` (un second rafraîchissement doublait les commandes).

Les identifiants historiques `open_page("nextcloud"|"postgres"|"services")`
continuent de fonctionner : `main_window` les redirige vers cette page avec
`onglet=…` (voir `_open_page`).

Fonction pure (sans Qt), testée par `tests/test_apps.py` : `postgres_absente`.
Importer ce module charge PySide6 mais
n'instancie aucun widget.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QVBoxLayout,
    QWidget,
)

from common_styles import apply_title_style_to_label
from core.docker_api import parse_docker_ps
from custom_widgets import SafeComboBox, SegmentedSwitch
from ui.helpers import DynamicTabWidget

# Imports directs : les pages montées ici existent toutes et sont requises.
# L'ancien import « défensif » ne protégeait plus rien — la vue Applications
# importe elle-même Nextcloud sans précaution —, il laissait seulement croire
# qu'un onglet pouvait manquer (revue du 28/09/2026).
from modules import applications_v1 as _applications_v1
from modules import postgres as _postgres
from modules import services as _services_mod
from modules.postgres import CMD_DOCKER_PS


# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
_POSTGRES_METIER = "postgres-metier"


def _noms_conteneurs_postgres(nom_configure: str = "") -> tuple[str, ...]:
    """Noms du cluster administré, dont celui créé par le parcours PostgreSQL.

    `postgres-metier` compte même sans réglage : c'est le parcours de l'appli
    qui le crée, son nom est connu d'avance.
    """
    nom_configure = (nom_configure or "").strip()
    return tuple(dict.fromkeys(n for n in (nom_configure, _POSTGRES_METIER) if n))


def postgres_absente(sortie_ps, nom_conteneur: str = "") -> bool:
    """Vrai seulement si le conteneur `postgres_container` des réglages est absent.

    Matche par NOM de conteneur (réglage ou `postgres-metier` créé par le
    parcours d'installation), pas par image : un `postgres:*` d'une autre appli
    (Paperless, par exemple) ne doit pas compter comme « le » Postgres. Sans nom connu, ou avec `None` (échec de lecture, pas
    connecté), c'est un état inconnu, pas une preuve d'absence. Une chaîne
    vide issue d'un `docker ps` réussi prouve au contraire l'absence. Un cluster
    arrêté mais présent (`c.running` faux) compte
    comme installé : il reste pilotable (redémarrage) depuis cette page.
    Fonction pure.
    """
    if sortie_ps is None:
        return False
    # Sans réglage, on ne sait pas quel nom chercher : `postgres-metier` absent
    # ne prouve rien (le cluster peut porter un autre nom). État inconnu.
    if not (nom_conteneur or "").strip():
        return False
    noms = _noms_conteneurs_postgres(nom_conteneur)
    conteneurs = [c for c in parse_docker_ps(sortie_ps) if c.name in noms]
    return not conteneurs


# ============================================================================
#                                  PAGE
# ============================================================================
# (nom canonique pour set_params, titre affiché, module embarqué).
_ONGLETS = (
    ("applications_v1", "Applications", _applications_v1),
    ("postgres", "Postgres", _postgres),
    ("services", "Mes services", _services_mod),
)

# Alias acceptés par set_params → nom canonique d'onglet.
_ALIAS_ONGLETS = {"mes_services": "services"}

# Durée de vie du cache de la lecture `docker ps`. La page se rafraîchit
# à chaque fois qu'elle redevient visible (`showEvent`) : sans cache, aller-
# retour entre onglets rejoue `docker exec … occ status` et `docker ps` à
# chaque passage — inutile, et bruyant côté serveur quand la réponse est un
# échec systématique (« No such container ») pour qui n'a pas l'appli
# (constaté le 25/08/2026). Volontairement courte : une installation faite
# entre-temps doit réapparaître vite, pas au prochain lancement de l'appli.
_DUREE_CACHE_S = 180.0


class AppsPage(QWidget):
    """Page « App' » : trois onglets composites."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._config = services.config
        self._ssh = getattr(services, "ssh", None)
        self._noms_onglets: list[str] = []   # index d'onglet → nom (set_params)
        # Cache de `docker ps` : (sortie, horodatage `time.monotonic()`) ou None
        # tant qu'aucune lecture n'a abouti. Voir `_DUREE_CACHE_S`.
        self._cache_postgres: tuple[str | None, float] | None = None
        self._generation_docker = 0
        # Vrai une fois l'onglet Postgres demandé explicitement pour un conteneur
        # (bouton de la fiche d'une application) : la preuve d'absence ne porte
        # que sur les noms des réglages, et ne doit pas cacher sous les yeux de
        # l'utilisateur l'onglet qu'il vient d'ouvrir. Oublié à la déconnexion.
        self._postgres_demande = False
        self._build()
        signal_etat = getattr(self._ssh, "state_changed", None)
        if signal_etat is not None:
            signal_etat.connect(self._on_ssh_state)

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        title = QLabel("App'")
        apply_title_style_to_label(title, "main")
        layout.addWidget(title)

        # Onglets construits À LA CRÉATION (pas de chargement paresseux : le
        # smoke test doit tout construire).
        self._tabs = DynamicTabWidget()
        titres_onglets: list[str] = []
        for nom, titre, module in _ONGLETS:
            page = self._construire_onglet(module, self._services)
            self._tabs.addTab(page, titre)
            self._noms_onglets.append(nom)
            titres_onglets.append(titre)
        # Barre d'onglets native masquée au profit d'un SegmentedSwitch — la
        # taille compensée par `DynamicTabWidget` (ui/helpers.py) ne réserve
        # alors plus de bande vide fantôme à la place de la barre cachée.
        self._onglets_switch = SegmentedSwitch(titres_onglets)
        self._onglets_combo = SafeComboBox()
        self._onglets_combo.addItems(titres_onglets)
        self._tabs.tabBar().hide()
        self._onglets_switch.changed.connect(self._tabs.setCurrentIndex)
        self._onglets_combo.activated.connect(self._tabs.setCurrentIndex)
        self._tabs.currentChanged.connect(self._onglets_switch.set_index)
        self._tabs.currentChanged.connect(self._onglets_combo.setCurrentIndex)
        layout.addWidget(self._onglets_switch, 0, Qt.AlignLeft)
        layout.addWidget(self._onglets_combo)
        layout.addWidget(self._tabs, 1)
        self._appliquer_navigation_compacte()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_navigation_compacte()

    def _appliquer_navigation_compacte(self):
        if not hasattr(self, "_onglets_combo"):
            return
        compacte = self.width() < 680
        self._onglets_switch.setVisible(not compacte)
        self._onglets_combo.setVisible(compacte)

    @staticmethod
    def _construire_onglet(module, services):
        """Instancie la page d'un module. Une erreur de construction remonte :
        le smoke test est là pour l'attraper."""
        return module.get_page().factory(services)

    @staticmethod
    def _valeur_en_cache(cache):
        """Renvoie `cache` s'il est encore frais (< `_DUREE_CACHE_S`), sinon None."""
        if not cache:
            return None
        if time.monotonic() - cache[-1] >= _DUREE_CACHE_S:
            return None
        return cache

    def _rafraichir_lecture(self, forcer=False):
        """Relit `docker ps` (non bloquant) pour la visibilité de l'onglet Postgres.

        Seulement connecté, et si le cache a expiré (`forcer`, via F5, l'ignore).
        """
        connecte = bool(self._ssh) and self._ssh.is_connected()
        if not connecte:
            self._generation_docker += 1
            self._maj_visibilite_onglet("postgres", False)
        elif not forcer and (cache := self._valeur_en_cache(self._cache_postgres)):
            sortie, _ = cache
            nom_conteneur = str(self._config.get("postgres_container") or "")
            self._maj_visibilite_onglet("postgres", postgres_absente(sortie, nom_conteneur))
        else:
            self._generation_docker += 1
            generation = self._generation_docker
            self._ssh.run_async(
                CMD_DOCKER_PS, lambda result, g=generation: self._on_docker_ps(result, g)
            )

    def _on_docker_ps(self, result, generation=None):
        if generation is not None and generation != self._generation_docker:
            return
        # None = lecture en échec ; "" = lecture réussie prouvant qu'il
        # n'existe aucun conteneur. Ne pas confondre ces deux situations.
        sortie = result.stdout if result.exit_code == 0 else None
        self._cache_postgres = (sortie, time.monotonic())
        nom_conteneur = str(self._config.get("postgres_container") or "")
        self._maj_visibilite_onglet("postgres", postgres_absente(sortie, nom_conteneur))

    def _maj_visibilite_onglet(self, nom: str, absente: bool):
        """Masque ou montre l'onglet `nom` d'après la dernière lecture connue.

        L'onglet est CONSTRUIT dans tous les cas (voir `_build` : pas de
        chargement paresseux, le smoke test doit tout construire) — seule sa
        visibilité dans la barre change. Tant qu'aucune lecture n'a confirmé
        l'absence (pas connecté, lecture en échec), l'onglet reste visible :
        on ne masque que sur une preuve, jamais par défaut.
        """
        if nom == "postgres" and self._postgres_demande:
            absente = False
        if nom in self._noms_onglets:
            index = self._noms_onglets.index(nom)
            self._tabs.setTabVisible(index, not absente)
            self._onglets_switch.set_segment_visible(index, not absente)
            self._onglets_combo.view().setRowHidden(index, absente)

    # ------------------------------------------------- cycle de vie / API
    def showEvent(self, event):
        super().showEvent(event)
        self._rafraichir_lecture()

    def refresh(self):
        """F5 (contrat de `main_window`) : lecture relue (cache ignoré), puis
        l'onglet affiché. Seulement s'il est visible : `main_window` appelle
        aussi `refresh()` pour précharger une page cachée à la connexion, et
        l'onglet se relira de toute façon à son premier affichage."""
        self._rafraichir_lecture(forcer=True)
        if not self.isVisible():
            return
        rafraichir = getattr(self._tabs.currentWidget(), "refresh", None)
        if callable(rafraichir):
            rafraichir()

    def _on_ssh_state(self, state: str):
        """Invalide les lectures en vol et actualise la page après reconnexion."""
        if state == "connecté":
            self._cache_postgres = None
            if self.isVisible():
                self._rafraichir_lecture(forcer=True)
            return
        self._generation_docker += 1
        self._cache_postgres = None
        self._postgres_demande = False
        self._maj_visibilite_onglet("postgres", False)

    def set_params(self, onglet=None, **params):
        """Sélectionne l'onglet nommé (`applications_v1`/`postgres`/`services`).

        Accepte l'alias `mes_services`. Appelé par `open_page(page_id, **params)`
        de main_window, notamment via la redirection des identifiants historiques.
        `onglet="postgres", conteneur=…` (fiche d'une application) montre
        l'onglet même masqué et y présélectionne ce conteneur.
        """
        if not onglet:
            return
        canonique = _ALIAS_ONGLETS.get(onglet, onglet)
        if canonique == "postgres" and params.get("conteneur"):
            # Envoi explicite depuis une fiche d'application : l'onglet doit
            # s'ouvrir même si le conteneur des réglages est absent.
            self._postgres_demande = True
            self._maj_visibilite_onglet("postgres", False)
        if canonique in self._noms_onglets:
            index = self._noms_onglets.index(canonique)
            if self._tabs.isTabVisible(index):
                # Paramètres transmis AVANT d'afficher l'onglet : le
                # rafraîchissement déclenché par le changement d'onglet porte
                # ainsi déjà sur la bonne cible (le conteneur Postgres demandé).
                widget = self._tabs.widget(index)
                transmettre = getattr(widget, "set_params", None)
                if params and callable(transmettre):
                    transmettre(**params)
                self._tabs.setCurrentIndex(index)


def get_page():
    """Descripteur de la page (découvert par importlib dans main_window)."""
    from ui.main_window import PageDef

    return PageDef("apps", "App'", 30, AppsPage)
