"""Garde-fous des agencements destinés aux petits écrans."""

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QBoxLayout, QDockWidget, QMainWindow, QWidget

from modules.console import ConsolePage
from modules.depannage import DepannagePage
from ui.main_window import MainWindow


class _SignalFactice:
    def connect(self, _callback):
        pass


def _services_factices():
    ssh = SimpleNamespace(supporte_interactif=False, state_changed=_SignalFactice())
    return SimpleNamespace(ssh=ssh, vault=None, config=SimpleNamespace())


def test_console_place_les_actions_sous_la_saisie_en_mode_compact(qapp):
    page = ConsolePage(_services_factices())
    page.resize(560, 420)
    page.show()
    qapp.processEvents()

    assert page._commande_layout.direction() == QBoxLayout.TopToBottom
    assert page.minimumSizeHint().width() <= 400
    page.close()


def test_depannage_empile_les_colonnes_et_reste_defilable(qapp):
    page = DepannagePage(_services_factices())
    page.resize(560, 420)
    page.show()
    qapp.processEvents()

    assert page._colonnes.direction() == QBoxLayout.TopToBottom
    assert page.minimumSizeHint().width() <= 100
    page.close()


def test_journal_est_masque_puis_retabli_selon_la_hauteur(qapp):
    fenetre = QMainWindow()
    fenetre._SEUIL_JOURNAL_COMPACT = MainWindow._SEUIL_JOURNAL_COMPACT
    fenetre._journal_dock = QDockWidget("Journal", fenetre)
    fenetre._journal_dock.setWidget(QWidget())
    fenetre.addDockWidget(Qt.BottomDockWidgetArea, fenetre._journal_dock)
    fenetre._journal_masque_compact = False
    fenetre._journal_visible_avant_compact = False

    fenetre.resize(640, 480)
    MainWindow._actualiser_journal_compact(fenetre)
    assert fenetre._journal_dock.isHidden()

    fenetre.resize(900, 700)
    MainWindow._actualiser_journal_compact(fenetre)
    assert not fenetre._journal_dock.isHidden()
    fenetre.close()


# ---------------------------------------------------------------------------
#  Briques communes de mise en page (ui.helpers) et garde-fou « 11 pouces »
# ---------------------------------------------------------------------------
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractScrollArea, QLabel, QScrollArea, QTabWidget

from custom_widgets import SegmentedSwitch
from ui.helpers import ColonnesAdaptatives, ZoneDefilante

# Zone utile d'un portable de 11 pouces (1366×768 à 150 %, barre des tâches déduite).
LARGEUR_11_POUCES, HAUTEUR_11_POUCES = 910, 480

# Pages vérifiées à la taille d'un 11 pouces. La Console n'y figure pas : son
# portillon (mot de passe maître) ouvre un dialogue modal. Toute nouvelle page y
# entre d'office : le test échoue tant qu'elle déborde.
PAGES_ADAPTEES = (
    "dashboard", "logs", "stockage", "apps", "sauvegardes",
    "restauration", "updates", "depannage", "audit", "securite",
    "installation", "coffre", "coffre_recu",
)


def _panneau(largeur_min: int) -> QWidget:
    panneau = QWidget()
    panneau.setMinimumWidth(largeur_min)
    return panneau


def test_colonnes_adaptatives_s_empilent_quand_la_largeur_manque(qapp):
    colonnes = ColonnesAdaptatives(espacement=10)
    for _ in range(3):
        colonnes.ajouter(_panneau(200))

    colonnes.resize(700, 300)
    colonnes.show()
    qapp.processEvents()
    assert colonnes.cote_a_cote()   # 3 × 200 + 2 × 10 = 620 ≤ 700

    colonnes.resize(500, 300)
    qapp.processEvents()
    assert not colonnes.cote_a_cote()
    # Empilées, la largeur imposée est celle du plus large, pas la somme.
    assert colonnes.minimumSizeHint().width() == 200
    colonnes.close()


def test_zone_defilante_signale_un_contenu_trop_large(qapp):
    zone = ZoneDefilante()
    layout = zone.nouveau_contenu()
    layout.addWidget(_panneau(900))
    zone.resize(400, 300)
    zone.show()
    qapp.processEvents()
    assert zone.contenu_depasse()

    zone2 = ZoneDefilante()
    colonnes = ColonnesAdaptatives()
    colonnes.ajouter(_panneau(300))
    colonnes.ajouter(_panneau(300))
    zone2.nouveau_contenu().addWidget(colonnes)
    zone2.resize(400, 300)
    zone2.show()
    qapp.processEvents()
    assert not zone2.contenu_depasse()
    zone.close()
    zone2.close()


def test_segmented_switch_garde_l_esperluette_des_libelles(qapp):
    switch = SegmentedSwitch(["Sauvegarder & historique", "Couverture"])
    assert switch._buttons[0].text() == "Sauvegarder && historique"   # affiché « & »


def _defauts_petit_ecran(racine: QWidget) -> list[str]:
    """Défauts de mise en page visibles : défilement horizontal, ou défilement
    vertical dans un défilement vertical."""
    defauts = []
    zones = [
        z for z in racine.findChildren(QScrollArea)
        if z.isVisible() and z.viewport().width() > 40
    ]
    for z in zones:
        if z.horizontalScrollBar().isVisible():
            defauts.append("défilement horizontal")
        if isinstance(z, ZoneDefilante) and z.contenu_depasse():
            defauts.append("contenu plus large que la zone")
    verticales = [z for z in zones if z.verticalScrollBar().isVisible()]
    for z in verticales:
        parent = z.parentWidget()
        while parent is not None and parent is not racine:
            if parent in verticales:
                defauts.append("défilement vertical imbriqué")
                break
            parent = parent.parentWidget()
    return defauts


@pytest.fixture
def fenetre_fake(qapp, tmp_path, monkeypatch):
    """MainWindow en simulation, isolée : config et réglages Qt dans tmp_path."""
    from common_styles import appliquer_theme_application
    from core.config import Config
    from core.ssh import make_ssh_service
    from core.vault import Vault

    # Le thème réel (police Faune Text, repli Segoe UI) : sans lui, la police de
    # repli du mode hors écran est plus large et fausse toutes les mesures.
    ancien = (qapp.style().objectName(), qapp.font(), qapp.palette(), qapp.styleSheet())
    appliquer_theme_application(qapp)

    # `closeEvent` et la barre latérale écrivent dans QSettings : on les envoie
    # dans un fichier temporaire, jamais dans le registre de l'utilisateur.
    ancien_format = QSettings.defaultFormat()
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "qt"))
    # Pas de dialogue modal « mot de passe sudo » à la connexion.
    monkeypatch.setattr(MainWindow, "_proposer_sudo_si_inconnu", lambda self: None)

    config = Config(str(tmp_path / "config.json"))
    ssh = make_ssh_service(True, config)
    fenetre = MainWindow(ssh, config, fake=True, vault=Vault(config))
    fenetre.show()
    ssh.connect_to(config.get("host"), config.get("port"), config.get("user"),
                   config.get("key_path"))
    try:
        yield fenetre
    finally:
        ssh.attendre_fin_des_flux()
        QSettings.setDefaultFormat(ancien_format)
        style, police, palette, feuille = ancien
        qapp.setStyleSheet(feuille)
        qapp.setStyle(style)
        qapp.setFont(police)
        qapp.setPalette(palette)


def test_pages_adaptees_tiennent_sur_un_11_pouces(fenetre_fake):
    fenetre_fake.resize(LARGEUR_11_POUCES, HAUTEUR_11_POUCES)
    QTest.qWait(1200)

    rapport = []
    for page_id in PAGES_ADAPTEES:
        fenetre_fake._select_page(page_id)
        QTest.qWait(400)
        page = fenetre_fake._pages[page_id]
        onglets = page.findChildren(QTabWidget)
        nombre = onglets[0].count() if onglets else 1
        for i in range(nombre):
            if onglets:
                onglets[0].setCurrentIndex(i)
                QTest.qWait(300)
            for defaut in sorted(set(_defauts_petit_ecran(page))):
                rapport.append(f"{page_id} (onglet {i}) : {defaut}")

    assert not rapport, "\n".join(rapport)


def test_onglet_application_des_reglages_tient_sur_un_petit_ecran(fenetre_fake, qapp):
    from ui.reglages_application import OngletApplication

    services = fenetre_fake._services
    onglet = OngletApplication(services.config, services.vault)
    onglet.resize(560, 520)
    onglet.show()
    QTest.qWait(200)
    assert not _defauts_petit_ecran(onglet)
    onglet.close()
