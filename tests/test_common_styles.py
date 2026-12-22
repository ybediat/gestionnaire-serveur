"""Tests ciblés du thème global Qt."""

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import QMenu, QWidget

from common_styles import (
    _installer_menus_arrondis,
    get_complete_stylesheet,
    get_menu_style,
)
from custom_widgets import SafeComboBox
from ui.main_window import _StatusChip


def test_style_global_habille_barre_et_popup():
    style = get_complete_stylesheet()

    assert "QMenuBar::item:selected" in style
    assert "QStatusBar::item" in style
    assert "QMenu::item:selected" in get_menu_style()
    assert "border-radius" in get_menu_style()


def test_filtre_menu_retire_le_fond_natif(qapp):
    _installer_menus_arrondis(qapp)
    menu = QMenu()
    menu.addAction("Réglages…")
    menu.ensurePolished()
    qapp.sendEvent(menu, QEvent(QEvent.Type.Polish))

    assert menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert not menu.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
    assert menu.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert not menu.autoFillBackground()

    menu.resize(menu.sizeHint())
    qapp.sendEvent(menu, QEvent(QEvent.Type.Resize))
    assert not menu.mask().contains(QPoint(0, 0))
    assert menu.mask().contains(menu.rect().center())


def test_combo_decoupe_le_conteneur_natif_de_sa_liste(qapp):
    combo = SafeComboBox()
    combo.addItems(["Serveur principal", "Serveur de secours"])
    combo.resize(180, 32)
    combo.showPopup()
    qapp.processEvents()

    popup = combo.view().window()
    assert popup is not combo
    assert popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert popup.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert not popup.mask().contains(QPoint(0, 0))
    assert popup.mask().contains(popup.rect().center())
    assert not combo.view().mask().contains(QPoint(0, 0))
    assert popup.objectName() == "popupComboArrondi"
    combo.hidePopup()


def test_vignette_statut_ne_peint_pas_un_fond_carre(qapp):
    fond = QWidget()
    fond.resize(180, 60)
    fond.setStyleSheet("background: #ffffff;")
    chip = _StatusChip("#c0504d", fond)
    chip.setText("Sauvegardes OK")
    chip.adjustSize()
    chip.move(10, 10)
    fond.show()
    qapp.processEvents()

    image = fond.grab().toImage()
    coin = image.pixelColor(chip.x(), chip.y())
    coeur = image.pixelColor(chip.x() + 5, chip.y() + chip.height() // 2)
    assert coin.name() == "#ffffff"
    # Fond TEINTÉ (translucide), pas un aplat opaque (12/09/2026) : le centre
    # n'est ni blanc pur (quelque chose est peint) ni la couleur pleine (ce
    # n'est plus un aplat) — et visiblement rougeâtre, cohérent avec #c0504d.
    assert coeur.name() not in ("#ffffff", "#c0504d")
    assert coeur.red() > coeur.green() and coeur.red() > coeur.blue()
