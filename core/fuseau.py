"""core/fuseau.py — Fuseau horaire du PC, pour régler celui du serveur (07/12/2026).

L'étape « Régler le fuseau horaire » de Base saine imposait Europe/Paris. Elle
reprend désormais le fuseau de CE PC (jeton `__FUSEAU__`) : l'utilisateur
regarde son serveur depuis ce PC, les heures des journaux doivent être les
siennes.

`QTimeZone.systemTimeZoneId()` (QtCore, aucune dépendance en plus) rend déjà le
nom IANA attendu par `timedatectl` (« Europe/Paris », « America/Montreal »),
y compris sous Windows, où Qt convertit lui-même le nom Windows.

Le nom finit dans une commande : il est contrôlé (forme IANA seulement) avant
usage. Lecture impossible, nom douteux ou fuseau UTC (souvent un PC ou une
machine virtuelle jamais réglés) → Europe/Paris, le comportement d'avant.
"""
from __future__ import annotations

import re
import unicodedata

FUSEAU_PAR_DEFAUT = "Europe/Paris"

# Forme IANA : « Zone » ou « Zone/Ville » (au plus deux « / » : America/Argentina/Salta).
# Lettres ASCII, chiffres, `_`, `-`, `+` seulement : rien qui puisse sortir d'un
# argument de commande.
_FORME_IANA = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}")

# Fuseaux qui trahissent un PC non réglé plutôt qu'un choix : on garde le défaut.
_NON_REGLES = {"utc", "gmt", "etc/utc", "etc/gmt", "universal", "zulu", "etc/universal",
               "etc/zulu", "localtime"}


def fuseau_valide(nom) -> str:
    """Nom IANA propre (normalisé, contrôlé), ou "" s'il n'est pas utilisable."""
    texte = unicodedata.normalize("NFKC", str(nom or "")).strip()
    if not _FORME_IANA.fullmatch(texte) or texte.casefold() in _NON_REGLES:
        return ""
    return texte


def fuseau_du_pc() -> str:
    """Fuseau IANA de ce PC, ou Europe/Paris s'il est illisible ou non réglé."""
    try:
        from PySide6.QtCore import QTimeZone

        brut = bytes(QTimeZone.systemTimeZoneId()).decode("ascii", "replace")
    except Exception:  # noqa: BLE001 — Qt absent ou fuseau illisible : défaut
        return FUSEAU_PAR_DEFAUT
    return fuseau_valide(brut) or FUSEAU_PAR_DEFAUT
