from unittest.mock import MagicMock
from ui.unlock_dialog import MainWindowLoader


def test_loader_instantiation():
    config = MagicMock()
    vault = MagicMock()
    loader = MainWindowLoader(fake=True, config=config, vault=vault)
    assert loader.fake is True
    assert loader.config is config
    assert loader.vault is vault
    assert loader.smoke is False
    assert loader.window is None
    assert loader.loaded is False
