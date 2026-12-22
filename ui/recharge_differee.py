"""ui/recharge_differee.py — relecture des données locales remise à la fin d'une
opération (relecture du commit 08af354, 14/12/2026).

Après une connexion, le contrôleur de l'état du serveur peut réécrire les
fichiers du profil (sources de sauvegarde, comptes Postgres, services…) ; les
pages ouvertes les relisent par `recharger_donnees_locales`. Une page occupée
(sauvegarde, restauration, routine en cours) ne peut pas le faire tout de suite :
sa liste en mémoire sert encore à l'opération. Sans rappel, son prochain
enregistrement réécrirait l'ancienne liste, qui l'emporterait sur le serveur.

Ce mélange remplace l'attribut `_busy` par une propriété : quand il repasse à
False et qu'une relecture a été refusée entre-temps, elle est relancée au tour
de boucle suivant (jamais au milieu du code qui vient de libérer la page).
"""
from __future__ import annotations

from PySide6.QtCore import QTimer


class RechargeDiffereeMixin:
    """À placer AVANT `QWidget` dans les bases de la page.

    La page appelle `self._noter_recharge_differee()` dans
    `recharger_donnees_locales` quand elle est occupée.
    """

    @property
    def _busy(self) -> bool:
        return bool(self.__dict__.get("_busy_etat", False))

    @_busy.setter
    def _busy(self, valeur) -> None:
        self.__dict__["_busy_etat"] = bool(valeur)
        if not valeur and self.__dict__.get("_recharge_en_attente"):
            # Tour de boucle suivant : l'opération qui vient de finir peut
            # encore réserver la page aussitôt (file d'attente des Services).
            QTimer.singleShot(0, self, self._recharge_differee)

    def _noter_recharge_differee(self) -> None:
        self.__dict__["_recharge_en_attente"] = True

    def _recharge_differee(self) -> None:
        if self._busy or not self.__dict__.get("_recharge_en_attente"):
            return  # de nouveau occupée : la prochaine libération relancera
        self.__dict__["_recharge_en_attente"] = False
        recharger = getattr(self, "recharger_donnees_locales", None)
        if callable(recharger):
            recharger()
