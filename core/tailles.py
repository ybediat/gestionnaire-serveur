"""core/tailles.py — écriture d'une taille en octets pour l'affichage.

Une seule règle pour toute l'appli (relecture bêta lot 4, O6) : base 1024,
unités « o, Ko, Mo, Go, To », une décimale, virgule française. Avant, huit
fonctions en double donnaient « 1.2 Go » dans Sauvegardes et « 1,2 Go » dans
Stockage pour le même fichier.

Restent à part, volontairement : `core/smart.py` (octets ÉCRITS sur un disque,
en base 1000 comme les fabricants l'annoncent) et `core/stats_application.py`
(Kio/Mio des statistiques Docker, qui parlent ainsi).
"""
from __future__ import annotations

_UNITES = ("o", "Ko", "Mo", "Go", "To")


def taille_lisible(octets, vide: str = "") -> str:
    """`octets` → « 512 o », « 1,5 Ko », « 3,6 To ». `vide` si illisible."""
    if octets is None or isinstance(octets, bool):
        return vide
    try:
        valeur = float(max(0, int(octets)))
    except (TypeError, ValueError, OverflowError):
        return vide
    for unite in _UNITES:
        if valeur < 1024 or unite == _UNITES[-1]:
            if unite == "o":
                return f"{int(valeur)} o"
            return f"{valeur:.1f} {unite}".replace(".", ",")
        valeur /= 1024
    return vide  # pragma: no cover
