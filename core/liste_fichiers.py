"""core/liste_fichiers.py — logique pure des listes de fichiers (sans Qt).

Partagée par les deux explorateurs de l'appli (27/11/2026) :
  * l'explorateur du serveur (`modules/applications_v1.ExplorateurStockage`,
    « Voir le contenu » d'un stockage et « Explorer » d'un disque) ;
  * l'onglet FTP / SFTP de la page Stockage (`modules/fichiers.py`).

L'affichage commun vit dans `ui/vue_fichiers.py` ; ici ne se trouve que ce qui
se teste sans fenêtre : l'élément affiché, les dates en JJ/MM/AAAA, le filtre
de recherche normalisé, l'ordre de tri, les droits lisibles, le fil d'Ariane
borné à une racine et la place libre.
"""
from __future__ import annotations

import posixpath
import stat as stat_mod
import unicodedata
from dataclasses import dataclass
from datetime import datetime

# Genres d'élément, mêmes lettres que `find -printf %y` : d dossier, f fichier,
# l lien symbolique ; tout le reste (socket, périphérique…) devient « autre ».
GENRE_DOSSIER = "d"
GENRE_FICHIER = "f"
GENRE_LIEN = "l"
GENRE_AUTRE = "x"

LIBELLES_GENRE = {
    GENRE_DOSSIER: "Dossier",
    GENRE_FICHIER: "Fichier",
    GENRE_LIEN: "Lien",
    GENRE_AUTRE: "Autre",
}

# Colonnes de la vue, dans l'ordre d'affichage. Chaque explorateur choisit
# celles qu'il montre (le FTP n'a pas toujours propriétaire ni droits).
COL_NOM, COL_TYPE, COL_TAILLE, COL_DATE, COL_PROPRIETAIRE, COL_DROITS = range(6)
TITRES_COLONNES = ("Nom", "Type", "Taille", "Modification", "Propriétaire", "Droits")


@dataclass(frozen=True)
class ElementFichier:
    """Une ligne de la liste, quel que soit l'explorateur qui l'a lue.

    `chemin` : chemin complet côté serveur (POSIX). `horodatage` : secondes
    depuis 1970, sert au tri (None = inconnu). `date` : déjà mise en forme
    JJ/MM/AAAA HH:MM, ou "" si inconnue.
    """

    nom: str
    genre: str
    chemin: str
    taille: int | None = None
    date: str = ""
    horodatage: float | None = None
    proprietaire: str = ""
    droits: str = ""

    @property
    def est_dossier(self) -> bool:
        return self.genre == GENRE_DOSSIER


# ---------------------------------------------------------------- dates
def date_depuis_horodatage(horodatage) -> str:
    """Secondes depuis 1970 → `JJ/MM/AAAA HH:MM` à l'heure de ce PC (Europe/Paris).

    `find -printf %T@` donne des secondes UTC : la conversion locale évite de
    dépendre du fuseau réglé sur le serveur. Valeur illisible → ""."""
    try:
        valeur = float(str(horodatage).strip())
    except (TypeError, ValueError):
        return ""
    if valeur <= 0:
        return ""
    try:
        return datetime.fromtimestamp(valeur).strftime("%d/%m/%Y %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def date_fr(brut: str) -> str:
    """Remet une date lue n'importe où au format `JJ/MM/AAAA[ HH:MM]`.

    Accepte `AAAA-MM-JJ[ HH:MM[:SS]]` (ancien format de l'explorateur, ISO) et
    laisse telle quelle une date déjà au bon format. Un format inconnu (sortie
    `LIST` d'un vieux serveur FTP, « Nov 27 10:00 ») est rendu tel quel plutôt
    que deviné : une date inventée serait pire qu'une date brute."""
    texte = unicodedata.normalize("NFKC", brut or "").strip()
    if not texte:
        return ""
    texte_iso = texte.replace("T", " ")
    for motif, sortie in (
        ("%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M"),
        ("%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"),
        ("%Y-%m-%d", "%d/%m/%Y"),
    ):
        try:
            # Fractions de seconde (`find %T+`) ignorées.
            return datetime.strptime(texte_iso.split(".")[0], motif).strftime(sortie)
        except ValueError:
            continue
    return texte


# --------------------------------------------------------------- tailles
def taille_lisible(octets) -> str:
    """Taille en o / Ko / Mo / Go / To, virgule décimale ; "" si inconnue."""
    if octets is None:
        return ""
    try:
        valeur = float(max(0, int(octets)))
    except (TypeError, ValueError):
        return ""
    for unite in ("o", "Ko", "Mo", "Go", "To"):
        if valeur < 1024 or unite == "To":
            if unite == "o":
                return f"{int(valeur)} o"
            return f"{valeur:.1f} {unite}".replace(".", ",")
        valeur /= 1024
    return ""  # pragma: no cover


# ------------------------------------------------------------- recherche
_BLANCS_SPECIAUX = {
    " ": " ",  # espace insécable
    " ": " ",  # espace fine insécable
    " ": " ",  # espace tabulaire
    " ": " ",  # espace fine
    "\t": " ",
}


def normaliser_recherche(texte: str) -> str:
    """Forme de comparaison : sans accents, sans casse, blancs Unicode unifiés.

    « Été 2026 », « ete 2026 » et « ÉTÉ 2026 » (avec un espace insécable
    copié-collé) se retrouvent ainsi tous."""
    texte = unicodedata.normalize("NFKD", texte or "")
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    for special, espace in _BLANCS_SPECIAUX.items():
        texte = texte.replace(special, espace)
    return " ".join(texte.casefold().split())


def correspond(nom: str, recherche: str) -> bool:
    """Vrai si `nom` contient la recherche (vide = tout correspond)."""
    cible = normaliser_recherche(recherche)
    return not cible or cible in normaliser_recherche(nom)


# ------------------------------------------------------------------ tri
def cle_tri(element: ElementFichier, colonne: int):
    """Clé de tri d'une colonne, dossiers toujours regroupés devant.

    La vue inverse elle-même le regroupement en ordre décroissant pour que les
    dossiers restent en tête : cette clé ne porte que la valeur comparée."""
    if colonne == COL_TAILLE:
        valeur = element.taille if element.taille is not None else -1
    elif colonne == COL_DATE:
        valeur = element.horodatage if element.horodatage is not None else -1.0
    elif colonne == COL_TYPE:
        valeur = LIBELLES_GENRE.get(element.genre, "Autre").casefold()
    elif colonne == COL_PROPRIETAIRE:
        valeur = normaliser_recherche(element.proprietaire)
    elif colonne == COL_DROITS:
        valeur = element.droits
    else:
        valeur = normaliser_recherche(element.nom)
    # Nom en second critère : deux tailles égales restent dans un ordre stable.
    return (valeur, normaliser_recherche(element.nom))


def trier(elements, colonne: int = COL_NOM, decroissant: bool = False) -> list:
    """Dossiers d'abord, puis la colonne demandée (pour les tests et le repli)."""
    tries = sorted(elements, key=lambda e: cle_tri(e, colonne), reverse=decroissant)
    return sorted(tries, key=lambda e: not e.est_dossier)


# --------------------------------------------------------------- droits
def droits_lisibles(mode) -> str:
    """Droits Unix lisibles (`rwxr-xr-x`) depuis un mode octal ou numérique.

    Accepte « 755 », « 0644 », 0o755 ou un `st_mode` complet ; "" si illisible.
    La première lettre (type de fichier) n'est pas reprise : la colonne Type
    le dit déjà."""
    if mode is None or mode == "":
        return ""
    try:
        valeur = int(mode, 8) if isinstance(mode, str) else int(mode)
    except (TypeError, ValueError):
        return ""
    return stat_mod.filemode(valeur | stat_mod.S_IFREG)[1:]


# ---------------------------------------------------------- fil d'Ariane
def fil_ariane(chemin: str, racine: str = "/") -> list[tuple[str, str]]:
    """[(libellé, chemin complet)] de `racine` jusqu'à `chemin`.

    La racine est le premier maillon (libellé = son chemin complet, pour que
    l'on sache d'où l'on part) ; au-dessus d'elle, rien n'est cliquable : un
    explorateur ouvert sur un stockage ne doit pas permettre d'en sortir."""
    racine = posixpath.normpath(racine or "/")
    chemin = posixpath.normpath(chemin or racine)
    morceaux = [(racine, racine)]
    if chemin == racine:
        return morceaux
    prefixe = racine.rstrip("/") + "/"
    if not chemin.startswith(prefixe):
        return morceaux
    courant = racine
    for partie in [p for p in chemin[len(prefixe):].split("/") if p]:
        courant = posixpath.join(courant, partie)
        morceaux.append((partie, courant))
    return morceaux


# ---------------------------------------------------------- place libre
def place_lisible(libre_ko, total_ko) -> str:
    """« 12,3 Go libres sur 931,5 Go » depuis `df -Pk` ; "" si illisible."""
    try:
        libre = int(libre_ko) * 1024
        total = int(total_ko) * 1024
    except (TypeError, ValueError):
        return ""
    if total <= 0 or libre < 0:
        return ""
    return f"{taille_lisible(libre)} libres sur {taille_lisible(total)}"
