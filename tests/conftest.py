"""tests/conftest.py — accès partagé aux fixtures.

Chaque fichier de test recopiait jusqu'ici le même bloc de calcul de chemin
(`_FIXTURES = os.path.join(os.path.dirname(...), "fixtures")`). Les tests écrits
à partir de la brique 21 passent par ici.

Les fichiers déjà en place ne sont pas convertis : ils marchent, et les toucher
en masse ferait du bruit pour rien. Le helper sert aux nouveaux.
"""
import os

import pytest

# Certains anciens modules de test créent un QCoreApplication dès leur import.
# Une QApplication ne peut plus le remplacer ensuite : on pose donc d'emblée
# l'instance graphique, en mode hors écran, pour toute la session de tests.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

_QAPP = QApplication.instance() or QApplication([])

# ============================================================================
#        TROUSSEAU FACTICE : LES TESTS NE TOUCHENT JAMAIS LE VRAI TROUSSEAU
# ============================================================================
# `core.fichiers_proteges` range sa clé dans le trousseau du système (Gestionnaire
# d'identifiants Windows, Secret Service sous Linux). Les tests ne doivent ni
# créer ni lire la vraie entrée de l'utilisateur : on remplace le backend par un
# trousseau en mémoire, DÈS l'import (certains `skipif` interrogent la protection
# au moment de la collecte, avant toute fixture). Résultat identique sur Windows
# et sur Linux : la protection est toujours « disponible » pendant les tests.
class TrousseauFactice:
    """Backend `keyring` minimal, en mémoire."""

    def __init__(self):
        self.entrees: dict[tuple[str, str], str] = {}
        self.erreur: Exception | None = None   # à poser pour simuler une panne

    def get_password(self, service, compte):
        if self.erreur:
            raise self.erreur
        return self.entrees.get((service, compte))

    def set_password(self, service, compte, valeur):
        if self.erreur:
            raise self.erreur
        self.entrees[(service, compte)] = valeur


from core import fichiers_proteges as _fp  # noqa: E402

# Plusieurs fichiers de test font `from tests.conftest import …` : ce module est
# alors chargé une seconde fois sous un autre nom. Le trousseau factice est donc
# rangé sur le module protégé pour que tous les chargements partagent LE MÊME.
TROUSSEAU_FACTICE = getattr(_fp, "_trousseau_factice_tests", None) or TrousseauFactice()
_fp._trousseau_factice_tests = TROUSSEAU_FACTICE
_fp._backend_trousseau = lambda: TROUSSEAU_FACTICE


@pytest.fixture(autouse=True)
def _protection_a_neuf(monkeypatch):
    """Chaque test repart d'un verdict de protection non calculé (caches vidés)."""
    monkeypatch.setattr(_fp, "_disponible", None)
    monkeypatch.setattr(_fp, "_mecanisme", None)
    monkeypatch.setattr(_fp, "_mecanisme_calcule", False)
    monkeypatch.setattr(_fp, "_cle_trousseau", None)
    monkeypatch.setattr(TROUSSEAU_FACTICE, "erreur", None)


CHEMIN_FIXTURES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)


def lire_fixture(nom: str) -> str:
    """Contenu d'un fichier de `fixtures/`, tel quel (séparateurs compris)."""
    with open(os.path.join(CHEMIN_FIXTURES, nom), encoding="utf-8") as f:
        return f.read()


@pytest.fixture(scope="session")
def fixture_texte():
    """Fixture pytest : `fixture_texte("pg_bases.txt")` → contenu du fichier."""
    return lire_fixture


@pytest.fixture(scope="session")
def qapp():
    """Application Qt unique pour les rares tests de widgets hors écran."""
    return _QAPP


# ============================================================================
#         DOUBLE SYNCHRONE DE `StreamHandle` (core/ssh.py) POUR LES TESTS
# ============================================================================
# Depuis que `DeroulementParcours._exec_commandes` (core/parcours.py) appelle
# `ssh.stream()` plutôt que `ssh.run_async()`, les doubles SSH synchrones des
# tests de parcours (`_SshSync`…) doivent aussi exposer `stream()`. Un vrai
# `StreamHandle` s'appuie sur un QThread et des signaux Qt : `stream_synchrone`
# rend l'équivalent sans thread ni boucle d'événements, dans le même esprit que
# `run_async(...)` → `on_done(...)` immédiat que ces doubles pratiquent déjà.
class SignalFactice:
    """Signal minimal : `connect()` REJOUE ce qui a déjà été émis.

    Un double synchrone émet tout AVANT que l'appelant n'ait eu la main pour se
    connecter (pas de thread, pas de boucle Qt) — sans ce rattrapage, les lignes
    et le code retour émis pendant `stream_synchrone()` seraient perdus.
    """

    def __init__(self):
        self._callbacks: list = []
        self._historique: list[tuple] = []

    def connect(self, cb):
        self._callbacks.append(cb)
        for valeur in list(self._historique):
            cb(*valeur)

    def disconnect(self, cb):
        if cb in self._callbacks:
            self._callbacks.remove(cb)

    def emit(self, *valeur):
        if self._callbacks:
            for cb in list(self._callbacks):
                cb(*valeur)
        else:
            self._historique.append(valeur)


class StreamHandleFactice:
    """Double synchrone de `StreamHandle` — sans QThread, sans pty."""

    def __init__(self):
        self.line_received = SignalFactice()
        self.finished = SignalFactice()
        self._stoppe = False

    def stop(self):
        self._stoppe = True


def stream_synchrone(stdout: str, stderr: str, code: int) -> StreamHandleFactice:
    """Handle déjà « joué » : les lignes de sortie puis le code, dans l'ordre."""
    handle = StreamHandleFactice()
    texte = (stdout or "") + (stderr or "")
    for ligne in texte.splitlines():
        handle.line_received.emit(ligne)
    handle.finished.emit(code)
    return handle


@pytest.fixture
def tmp_hors_systeme(monkeypatch):
    """Les essais qui rejouent un script dans une fausse zone de stacks la
    posent sous /tmp (tmp_path), que la règle des emplacements range parmi
    les dossiers du système (core/chemins_serveur.py, 22/12/2026) : on retire
    /tmp de cette liste pour le seul essai."""
    from core import chemins_serveur

    monkeypatch.setattr(chemins_serveur, "RACINES_SYSTEME",
                        tuple(r for r in chemins_serveur.RACINES_SYSTEME if r != "/tmp"))
