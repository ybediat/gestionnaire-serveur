"""core/console_history.py — historique chiffré des commandes de la console.

La page « Console » (brique 11) laisse lancer n'importe quelle commande sur le
serveur. On garde une trace des **100 dernières** pour pouvoir les rappeler
(flèches ↑/↓) sans jamais les écrire en clair sur le disque : l'historique vit
au même endroit que les autres secrets, dans le coffre chiffré (`vault.enc`,
voir `core/vault.py`), sous une seule clé JSON `console_history`.

Pas de nouvelle cryptographie : tout repose sur `vault.set_secret/get_secret`
(Fernet + scrypt). Conséquence directe : la persistance n'est possible que si le
coffre est **déverrouillé** (mot de passe maître activé et saisi). Sinon — coffre
absent, verrouillé, ou mode `--fake` — l'historique reste **en mémoire pour la
session** et n'est pas écrit sur le disque. Le comportement est le même côté
appelant : on ajoute, on relit ; seule la survie entre deux lancements change.

Logique volontairement SANS Qt (testée par `tests/test_console_history.py`) : le
coffre est injecté et peut être n'importe quel objet offrant `is_unlocked()`,
`get_secret(clé)` et `set_secret(clé, valeur)`.
"""
from __future__ import annotations

import json
from datetime import datetime

# Clé unique sous laquelle la liste JSON est rangée dans le coffre.
SECRET_KEY = "console_history"

# Nombre maximum d'entrées conservées (file glissante : au-delà, les plus
# anciennes tombent). 100 comme demandé.
MAX_ENTRIES = 100


class ConsoleHistory:
    """Historique des commandes, adossé au coffre chiffré (repli mémoire).

    Chaque entrée est un dict `{"commande": str, "date": "JJ/MM/AAAA HH:MM",
    "code": int|None}`. `code` vaut None tant que la commande n'a pas rendu son
    code retour (on horodate au lancement, on complète à la fin — voir `add`).
    """

    def __init__(self, vault=None):
        self._vault = vault
        # Liste en mémoire (source de vérité de la session), la plus RÉCENTE en
        # dernier. Chargée depuis le coffre s'il est déjà ouvert à la création.
        self._items: list[dict] = self._load()

    # ------------------------------------------------------------- lecture
    def items(self) -> list[dict]:
        """Copie des entrées, de la plus ancienne à la plus récente."""
        return list(self._items)

    def commands(self) -> list[str]:
        """Commandes seules, de la plus ancienne à la plus récente.

        Pratique pour alimenter le rappel ↑/↓ de la page. Les doublons
        consécutifs sont conservés (fidélité à ce qui a été tapé).
        """
        return [it["commande"] for it in self._items]

    def is_persistent(self) -> bool:
        """L'historique sera-t-il écrit sur le disque (coffre ouvert) ?"""
        return self._vault is not None and self._vault.is_unlocked()

    # ------------------------------------------------------------- écriture
    def add(self, commande: str, code: int | None = None) -> None:
        """Ajoute une commande en tête d'historique (récente), puis persiste.

        Les commandes vides (après strip) sont ignorées. La liste est plafonnée
        à `MAX_ENTRIES` : les plus anciennes sont retirées. La persistance est
        « au mieux » : si le coffre est verrouillé/absent, on garde en mémoire
        sans lever d'erreur.
        """
        commande = commande.strip()
        if not commande:
            return
        self._items.append({
            "commande": commande,
            "date": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "code": code,
        })
        # Ne garder que les MAX_ENTRIES plus récentes.
        if len(self._items) > MAX_ENTRIES:
            self._items = self._items[-MAX_ENTRIES:]
        self._save()

    def set_last_code(self, code: int) -> None:
        """Renseigne le code retour de la dernière commande ajoutée, puis persiste.

        Sans effet si l'historique est vide. Sert au schéma « horodater au
        lancement, compléter le code à la fin » de la page.
        """
        if not self._items:
            return
        self._items[-1]["code"] = code
        self._save()

    def reload(self) -> None:
        """Recharge depuis le coffre (à appeler après un déverrouillage tardif).

        Le portillon de la console peut ouvrir le coffre APRÈS la création de cet
        objet : on relit alors l'historique persisté pour ne pas repartir vide.
        Si rien n'est persisté, l'état mémoire courant est conservé.
        """
        loaded = self._load()
        if loaded:
            self._items = loaded

    def clear(self) -> None:
        """Vide l'historique (mémoire + coffre)."""
        self._items = []
        self._save()

    # ------------------------------------------------------------- interne
    def _load(self) -> list[dict]:
        """Lit la liste depuis le coffre. [] si absent, verrouillé ou illisible."""
        if self._vault is None or not self._vault.is_unlocked():
            return []
        blob = self._vault.get_secret(SECRET_KEY)
        if not blob:
            return []
        try:
            data = json.loads(blob)
        except (ValueError, TypeError):
            return []
        if not isinstance(data, list):
            return []
        return [it for it in data if isinstance(it, dict) and "commande" in it]

    def _save(self) -> None:
        """Écrit la liste dans le coffre si possible (silencieux sinon)."""
        if self._vault is None or not self._vault.is_unlocked():
            return  # repli mémoire-seule : rien à écrire
        # Liste vide → on efface la clé (valeur "" = suppression côté coffre) pour
        # ne pas laisser de résidu ; sinon on range la liste sérialisée.
        blob = json.dumps(self._items, ensure_ascii=False) if self._items else ""
        try:
            self._vault.set_secret(SECRET_KEY, blob)
        except Exception:
            # VaultLocked ou défaut d'écriture : on ne casse jamais la session
            # pour un historique. L'état mémoire reste correct.
            pass
