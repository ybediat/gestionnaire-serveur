"""tests/test_console_history.py — historique chiffré de la console (brique 11).

On teste la logique pure (sans Qt ni vrai coffre) : plafond à 100, sérialisation
JSON dans le coffre, repli mémoire quand le coffre est verrouillé/absent, et
rechargement après un déverrouillage tardif.

Le coffre est remplacé par un faux minimal offrant exactement l'API utilisée par
`ConsoleHistory` : `is_unlocked()`, `get_secret(clé)`, `set_secret(clé, valeur)`.
"""
from __future__ import annotations

import json

from core.console_history import MAX_ENTRIES, SECRET_KEY, ConsoleHistory


class FakeVault:
    """Coffre factice : un dict en mémoire, verrouillable à volonté."""

    def __init__(self, unlocked=True):
        self._unlocked = unlocked
        self._store: dict[str, str] = {}

    def is_unlocked(self) -> bool:
        return self._unlocked

    def get_secret(self, key: str):
        if not self._unlocked:
            return None
        return self._store.get(key) or None

    def set_secret(self, key: str, value: str) -> None:
        if not self._unlocked:
            raise RuntimeError("coffre verrouillé")
        if value:
            self._store[key] = value
        else:
            self._store.pop(key, None)


# --------------------------------------------------------------- persistance
def test_add_persiste_dans_le_coffre():
    vault = FakeVault(unlocked=True)
    hist = ConsoleHistory(vault)
    hist.add("docker ps", code=0)

    # La commande est bien écrite, chiffrée sous la clé attendue (ici en clair
    # côté faux coffre), et relisible en JSON.
    raw = vault.get_secret(SECRET_KEY)
    data = json.loads(raw)
    assert data[-1]["commande"] == "docker ps"
    assert data[-1]["code"] == 0
    assert "date" in data[-1]


def test_relecture_par_une_nouvelle_instance():
    vault = FakeVault(unlocked=True)
    ConsoleHistory(vault).add("uptime")
    # Une instance neuve sur le même coffre retrouve l'historique.
    assert ConsoleHistory(vault).commands() == ["uptime"]


def test_ordre_ancien_vers_recent():
    vault = FakeVault(unlocked=True)
    hist = ConsoleHistory(vault)
    for cmd in ("un", "deux", "trois"):
        hist.add(cmd)
    assert hist.commands() == ["un", "deux", "trois"]


# ------------------------------------------------------------------ plafond
def test_plafond_a_cent():
    vault = FakeVault(unlocked=True)
    hist = ConsoleHistory(vault)
    for i in range(MAX_ENTRIES + 25):
        hist.add(f"cmd {i}")
    cmds = hist.commands()
    assert len(cmds) == MAX_ENTRIES
    # Les plus anciennes sont tombées ; la plus récente est conservée.
    assert cmds[0] == "cmd 25"
    assert cmds[-1] == f"cmd {MAX_ENTRIES + 24}"


# ------------------------------------------------------------- code retour
def test_set_last_code():
    vault = FakeVault(unlocked=True)
    hist = ConsoleHistory(vault)
    hist.add("sleep 1")               # code None au lancement
    hist.set_last_code(0)             # complété à la fin
    assert hist.items()[-1]["code"] == 0


def test_set_last_code_sans_entree_ne_casse_pas():
    ConsoleHistory(FakeVault()).set_last_code(0)  # ne lève pas


# --------------------------------------------------------------- entrées vides
def test_commande_vide_ignoree():
    hist = ConsoleHistory(FakeVault())
    hist.add("   ")
    hist.add("")
    assert hist.commands() == []


def test_commande_strippee():
    hist = ConsoleHistory(FakeVault())
    hist.add("  docker ps  ")
    assert hist.commands() == ["docker ps"]


# ---------------------------------------------------------- repli mémoire-seule
def test_coffre_verrouille_reste_en_memoire():
    vault = FakeVault(unlocked=False)
    hist = ConsoleHistory(vault)
    hist.add("ls -la")                 # ne doit pas lever malgré le coffre fermé
    assert hist.commands() == ["ls -la"]        # présent en mémoire
    assert vault.get_secret(SECRET_KEY) is None  # mais rien écrit
    assert hist.is_persistent() is False


def test_sans_coffre_du_tout():
    hist = ConsoleHistory(None)
    hist.add("whoami")
    assert hist.commands() == ["whoami"]
    assert hist.is_persistent() is False


# ------------------------------------------------------ rechargement tardif
def test_reload_apres_deverrouillage():
    vault = FakeVault(unlocked=True)
    ConsoleHistory(vault).add("commande d'avant")  # historique déjà persisté

    vault._unlocked = False                        # coffre fermé au démarrage
    hist = ConsoleHistory(vault)                    # part donc vide
    assert hist.commands() == []

    vault._unlocked = True                         # portillon franchi
    hist.reload()
    assert hist.commands() == ["commande d'avant"]


def test_reload_conserve_la_memoire_si_rien_de_persiste():
    vault = FakeVault(unlocked=False)
    hist = ConsoleHistory(vault)
    hist.add("tapée hors ligne")
    vault._unlocked = True   # coffre ouvert mais vide
    hist.reload()
    assert hist.commands() == ["tapée hors ligne"]


# ---------------------------------------------------------------- effacement
def test_clear():
    vault = FakeVault(unlocked=True)
    hist = ConsoleHistory(vault)
    hist.add("docker ps")
    hist.clear()
    assert hist.commands() == []
    assert vault.get_secret(SECRET_KEY) is None


# ----------------------------------------------------------- coffre corrompu
def test_json_illisible_donne_liste_vide():
    vault = FakeVault(unlocked=True)
    vault._store[SECRET_KEY] = "pas du json {{{"
    assert ConsoleHistory(vault).commands() == []
