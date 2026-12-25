"""core/bibliotheque_parcours.py — logique de la bibliothèque des parcours.

Écran d'accueil de la page Installation & guides (refait le 24/12/2026 d'après
la maquette validée par Yannis) : un bandeau de connexion, puis les parcours en
cartes rangées par famille, avec une recherche. Ce module ne contient que des
fonctions PURES, sans Qt, testées par pytest (tests/test_bibliotheque_parcours.py) :

- `famille_du_parcours` / `ranger_parcours` : la famille de chaque parcours,
  d'après la table `parcours.FAMILLES_PARCOURS` (jamais d'identifiant dans la page) ;
- `normaliser` / `correspond` : la recherche, sans accents ni majuscules ;
- `bandeau_connexion` : ce que dit le bandeau (même serveur, autre, aucun, deux) ;
- `meme_serveur` : LA règle « même serveur que le reste de l'appli » (hôte,
  compte, port), pour le bandeau et pour l'état des parcours ;
- `resume_parcours` : où en est un parcours, d'après l'état rangé sur le serveur
  (`core/etat_parcours.py`) complété par ce que la session a constaté ;
- `carte_reprendre` : la carte « Reprendre » (dernier parcours ouvert sur ce serveur) ;
- `champs_optionnels_a_demander` : domaine / racine des données à demander
  avant le premier geste d'un parcours qui s'en sert.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from core.parcours import Etat, Parcours, est_en_place, etapes_de_la_voie
from core.presentation_etape import chapitres, est_resolue, texte_brut, titre_sans_numero

try:  # la table vit avec les parcours ; une absence ne casse pas la page
    from parcours import FAMILLES_PARCOURS
except ImportError:  # pragma: no cover — paquet parcours incomplet
    FAMILLES_PARCOURS = {}


# ============================================================================
#                                 FAMILLES
# ============================================================================
FAMILLE_MONTER = "monter"
FAMILLE_AJOUTER = "ajouter"
FAMILLE_PROTEGER = "proteger"
FAMILLE_FICHES = "fiches"

# Ordre d'affichage et titre de chaque famille.
FAMILLES: tuple[tuple[str, str], ...] = (
    (FAMILLE_MONTER, "Monter son serveur"),
    (FAMILLE_AJOUTER, "Ajouter des services"),
    (FAMILLE_PROTEGER, "Protéger ses données"),
    (FAMILLE_FICHES, "Fiches d'usage"),
)
TITRE_FAMILLE = dict(FAMILLES)

# Parcours de démonstration : visible seulement en simulation (--fake).
PARCOURS_DEMO = "demo"


def famille_du_parcours(parcours: Parcours, table: Mapping[str, Sequence[str]] | None = None) -> str:
    """Famille d'un parcours : une fiche d'usage va dans « Fiches d'usage » ;
    sinon la table décide, et un parcours absent de la table va dans
    « Ajouter des services » (un nouveau parcours apparaît sans rien changer)."""
    if getattr(parcours, "categorie", "installation") == "usage":
        return FAMILLE_FICHES
    table = FAMILLES_PARCOURS if table is None else table
    for famille, ids in table.items():
        if famille != FAMILLE_FICHES and parcours.parcours_id in ids:
            return famille
    return FAMILLE_AJOUTER


def ranger_parcours(
    tous: Iterable[Parcours], *, fake: bool, table: Mapping[str, Sequence[str]] | None = None
) -> dict[str, list[Parcours]]:
    """Les parcours rangés par famille, dans l'ordre d'affichage.

    Dans une famille, l'ordre de la table d'abord, puis les parcours absents
    de la table dans leur ordre de chargement. La démonstration n'apparaît
    qu'en simulation."""
    table = FAMILLES_PARCOURS if table is None else table
    ranges: dict[str, list[Parcours]] = {famille: [] for famille, _titre in FAMILLES}
    for parcours in tous:
        if parcours.parcours_id == PARCOURS_DEMO and not fake:
            continue
        ranges[famille_du_parcours(parcours, table)].append(parcours)

    def rang(famille: str, parcours: Parcours) -> tuple[int, int]:
        ids = tuple(table.get(famille, ()))
        return (ids.index(parcours.parcours_id), 0) if parcours.parcours_id in ids else (len(ids), 0)

    for famille, liste in ranges.items():
        # `sorted` est stable : à rang égal, l'ordre de chargement est gardé.
        ranges[famille] = sorted(liste, key=lambda p, f=famille: rang(f, p))
    return ranges


def numero_dans_famille(parcours_id: str, table: Mapping[str, Sequence[str]] | None = None) -> int:
    """Rang (1, 2, 3) d'un parcours de « Monter son serveur », 0 sinon."""
    table = FAMILLES_PARCOURS if table is None else table
    ids = tuple(table.get(FAMILLE_MONTER, ()))
    return ids.index(parcours_id) + 1 if parcours_id in ids else 0


# ============================================================================
#                               AGENCEMENT
# ============================================================================
# Largeur de page (px) à partir de laquelle « Monter son serveur » s'aligne sur
# une rangée reliée par des flèches (sinon : grille compacte, sans accroche), et
# à partir de laquelle les familles s'empilent en sections (sinon : un
# sélecteur à trois onglets et une seule grille visible).
SEUIL_MONTER_EN_LIGNE = 900
SEUIL_SECTIONS_EMPILEES = 1100
LARGEUR_CARTE = 250           # largeur visée d'une carte, pour le nombre de colonnes


@dataclass(frozen=True)
class AgencementBibliotheque:
    monter_en_ligne: bool
    sections_empilees: bool


def agencement_bibliotheque(largeur: int) -> AgencementBibliotheque:
    return AgencementBibliotheque(
        monter_en_ligne=largeur >= SEUIL_MONTER_EN_LIGNE,
        sections_empilees=largeur >= SEUIL_SECTIONS_EMPILEES,
    )


def colonnes_grille(largeur: int, nombre: int, largeur_carte: int = LARGEUR_CARTE) -> int:
    """Nombre de colonnes d'une grille de cartes : autant qu'il en tient, au
    moins une, jamais plus que de cartes."""
    if nombre <= 0:
        return 1
    return max(1, min(nombre, int(largeur) // max(1, largeur_carte)))


# ============================================================================
#                                 RECHERCHE
# ============================================================================
def normaliser(texte: str) -> str:
    """Texte comparable : sans accents, sans majuscules, espaces réduits.
    « Sécurité » et « securite » se trouvent l'un l'autre."""
    decompose = unicodedata.normalize("NFKD", str(texte or ""))
    sans_accents = "".join(c for c in decompose if not unicodedata.combining(c))
    return " ".join(sans_accents.casefold().split())


def texte_cherchable(parcours: Parcours) -> str:
    """Ce sur quoi porte la recherche : titre + description, en texte brut."""
    return normaliser(f"{parcours.titre} {texte_brut(parcours.description)}")


def correspond(parcours: Parcours, requete: str) -> bool:
    """Vrai si CHAQUE mot de la requête est dans le titre ou la description.
    Une requête vide garde tout."""
    mots = normaliser(requete).split()
    if not mots:
        return True
    texte = texte_cherchable(parcours)
    return all(mot in texte for mot in mots)


# ============================================================================
#                            ACCROCHE D'UNE CARTE
# ============================================================================
_TITRE_MD = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)


def accroche(parcours: Parcours) -> str:
    """Une ligne pour la carte : le premier intertitre de la description
    (« D'un Ubuntu vierge à une base saine »), sinon sa première phrase."""
    m = _TITRE_MD.search(parcours.description or "")
    if m:
        return texte_brut(m.group(1))
    texte = texte_brut(parcours.description or "")
    fin = re.search(r"[.!?…](?=\s|$)", texte)
    return texte[: fin.end()] if fin else texte


def titre_carte(parcours: Parcours) -> str:
    return titre_sans_numero(parcours.titre)


def est_multicible(parcours: Parcours) -> bool:
    """Le parcours agit sur un second serveur (étape dont la cible n'est pas
    le serveur principal)."""
    return any(getattr(e, "cible", "primaire") not in ("primaire", "locale") for e in parcours.etapes)


# ============================================================================
#                         OÙ EN EST UN PARCOURS
# ============================================================================
EN_COURS = "en_cours"
PAS_COMMENCE = "pas_commence"
FAIT = "fait"
INCONNU = "inconnu"          # rien de vérifié : la carte dit juste « N étapes »

LIBELLE_AVANCEMENT = {EN_COURS: "En cours", PAS_COMMENCE: "Pas commencé", FAIT: "Fait"}


@dataclass(frozen=True)
class ResumeParcours:
    avancement: str                          # EN_COURS / PAS_COMMENCE / FAIT / INCONNU
    fait: int                                # étapes en place
    total: int                               # étapes affichées (voie choisie)
    segments: tuple[tuple[str, int, int], ...]   # (chapitre, fait, total)
    prochaine: tuple[str, str] | None        # (etape_id, titre) de la prochaine à faire
    voies_au_choix: int                      # > 0 : aucune voie choisie (« 3 voies au choix »)
    verifie_le: str = ""                     # « JJ/MM/AAAA » de la vérification rangée, ou ""
    texte_mention: str = ""                  # remplace la mention calculée (carte du catalogue)

    @property
    def mention(self) -> str:
        """« 21 étapes », « 3 voies au choix », ou « 12/21 en place »."""
        if self.texte_mention:
            return self.texte_mention
        if self.voies_au_choix:
            return f"{self.voies_au_choix} voies au choix"
        if self.avancement in (EN_COURS, FAIT):
            return f"{self.fait}/{self.total} en place"
        return f"{self.total} étape{'s' if self.total > 1 else ''}"


def resume_parcours(
    parcours: Parcours, etats: Mapping[str, Etat] | None, voie: str = "",
    verifie_le: str = "",
) -> ResumeParcours:
    """Où en est `parcours`, d'après les états connus de ses étapes.

    `etats` : état par étape — l'état rangé sur le serveur, remplacé par ce que
    la page a constaté pendant la session (`core.etat_parcours.etats_affiches`).
    Une étape absente vaut « non vérifiée » ; aucun état connu → INCONNU.
    `verifie_le` : date (« JJ/MM/AAAA ») de la dernière vérification rangée.
    `voie` : voie choisie d'un parcours à embranchement ("" : pas encore choisie).
    """
    visibles = etapes_de_la_voie(parcours, voie)
    etats = etats or {}
    connus = [etats.get(e.etape_id) for e in visibles]
    fait = sum(1 for etat in connus if est_en_place(etat))
    resolues = sum(1 for etat in connus if est_resolue(etat))
    verifie = any(etat not in (None, Etat.NON_VERIFIEE) for etat in connus)

    if not verifie:
        avancement = INCONNU
    elif visibles and resolues == len(visibles):
        avancement = FAIT
    elif resolues or fait:
        avancement = EN_COURS
    else:
        avancement = PAS_COMMENCE

    segments = tuple(
        (c.titre, sum(1 for eid in c.etape_ids if est_en_place(etats.get(eid))), len(c.etape_ids))
        for c in chapitres(visibles)
    )
    prochaine = next(
        ((e.etape_id, e.titre) for e in visibles if not est_resolue(etats.get(e.etape_id))),
        None,
    )
    voies = (
        len(parcours.embranchement.voies)
        if parcours.embranchement is not None and not voie
        else 0
    )
    return ResumeParcours(avancement, fait, len(visibles), segments, prochaine, voies,
                          verifie_le if verifie else "")


# ============================================================================
#                              CARTE « REPRENDRE »
# ============================================================================
def hote_normalise(hote) -> str:
    """Adresse comparable : sans espaces (même insécables), casse, point final
    ni crochets IPv6. « Serveur.Local. » et « serveur.local » sont le même hôte.
    """
    texte = unicodedata.normalize("NFKC", str(hote or "")).strip()
    return texte.strip("[]").rstrip(".").casefold()


def _port(port) -> int:
    try:
        return int(str(port if port is not None else "").strip() or 22)
    except ValueError:
        return 22


def meme_serveur(hote, user, port, hote_appli, user_appli, port_appli) -> bool:
    """La connexion des parcours vise-t-elle le serveur du reste de l'appli ?

    LA règle, utilisée par le bandeau et par le magasin de l'état des parcours :
    même hôte (`hote_normalise`), même compte SSH (vide = root) ET même port
    (vide = 22). Le compte compte parce que le fichier d'état est dans son
    dossier ; le port, parce qu'une redirection de port peut mener à une autre
    machine derrière la même adresse."""
    hote_n = hote_normalise(hote)
    compte = str(user or "").strip() or "root"
    compte_appli = str(user_appli or "").strip() or "root"
    return (bool(hote_n) and hote_n == hote_normalise(hote_appli)
            and compte == compte_appli and _port(port) == _port(port_appli))


def repere_reprise(hote: str, parcours_id: str, etape_id: str) -> dict:
    """Ce que le profil retient pour « Reprendre » (clé `parcours_reprise`) :
    de simples identifiants et l'hôte visé, jamais de secret."""
    return {"hote": hote_normalise(hote), "parcours": parcours_id, "etape": etape_id or ""}


@dataclass(frozen=True)
class Reprise:
    parcours_id: str
    titre: str                # titre du parcours, sans numéro
    etape_id: str             # étape à rouvrir ("" : la première)
    etape_titre: str          # « » si inconnue
    mention: str              # « 12/21 en place », « 21 étapes »…


def _reprendre_fiche(parcours: Parcours, etape_id: str, etats_connus) -> Reprise | None:
    """Dernière fiche lue dans le catalogue : on propose de rouvrir CE logiciel,
    s'il n'est pas installé. Un menu n'a pas de « prochaine étape »."""
    from core import catalogue_logiciels as cl  # import local : il utilise ce module

    logiciel = cl.logiciel_de_l_etape(parcours, etape_id)
    if logiciel is None or logiciel.guide:
        return None
    if cl.est_installe(cl.Fiche(parcours, logiciel), etats_connus):
        return None
    return Reprise(parcours.parcours_id, logiciel.nom, etape_id, "", logiciel.accroche)


def carte_reprendre(
    repere,
    hote: str,
    catalogue: Mapping[str, Parcours],
    etats_connus: Mapping[str, Mapping[str, Etat]],
    voies: Mapping[str, str],
) -> Reprise | None:
    """La carte « Reprendre », ou None pour la masquer.

    Masquée si rien n'est retenu, si le dernier parcours a été ouvert sur un
    AUTRE serveur que celui visé maintenant (ou s'il n'y a pas de serveur),
    si ce parcours n'existe plus, ou s'il est terminé. L'étape proposée est la
    prochaine non faite quand on la connaît, sinon la dernière ouverte."""
    if not isinstance(repere, Mapping):
        return None
    hote = hote_normalise(hote)
    if not hote or hote_normalise(repere.get("hote")) != hote:
        return None
    parcours = catalogue.get(str(repere.get("parcours") or ""))
    if parcours is None:
        return None
    if parcours.presentation == "catalogue":
        return _reprendre_fiche(parcours, str(repere.get("etape") or ""), etats_connus)
    resume = resume_parcours(parcours, etats_connus.get(parcours.parcours_id), voies.get(parcours.parcours_id, ""))
    if resume.avancement == FAIT:
        return None
    titres = {e.etape_id: e.titre for e in parcours.etapes}
    if resume.prochaine is not None and resume.avancement != INCONNU:
        etape_id, etape_titre = resume.prochaine
    else:
        etape_id = str(repere.get("etape") or "")
        if etape_id not in titres:
            etape_id = ""
        etape_titre = titres.get(etape_id, "")
    return Reprise(parcours.parcours_id, titre_carte(parcours), etape_id, etape_titre, resume.mention)


# ============================================================================
#                           BANDEAU DE CONNEXION
# ============================================================================
@dataclass(frozen=True)
class LigneBandeau:
    niveau: str        # "meme" (vert), "autre" (orange), "aucun" (gris), "connexion", "erreur"
    texte: str
    bouton: str = ""   # rôle du bouton propre à la ligne : "revenir", "se_connecter", "second"
    libelle_bouton: str = ""


@dataclass(frozen=True)
class Bandeau:
    lignes: tuple[LigneBandeau, ...]
    libelle_autre: str      # « Autre serveur… » ou « Se connecter… »


def _compte(user: str, hote: str) -> str:
    return f"{user}@{hote}" if user else hote


def bandeau_connexion(
    *,
    etat: str,
    hote: str,
    user: str,
    nom_profil: str,
    hote_appli: str,
    user_appli: str = "",
    port: int | str = 22,
    port_appli: int | str = 22,
    multicible: bool = False,
    etat_second: str = "deconnecte",
    hote_second: str = "",
    user_second: str = "",
) -> Bandeau:
    """Ce que dit le bandeau de connexion de la bibliothèque.

    `etat` / `etat_second` : "connecte", "connexion", "erreur" ou "deconnecte".
    Le nom affiché est celui du profil de l'application ; s'il manque, son hôte.
    Un parcours à deux serveurs ouvert donne deux lignes (principal, second)."""
    nom = (nom_profil or "").strip() or (hote_appli or "").strip()
    compte = _compte(user, hote)
    # Même règle que l'état des parcours (`meme_serveur`) : hôte, compte, port.
    autre = bool(hote_normalise(hote_appli)) and not meme_serveur(
        hote, user, port, hote_appli, user_appli, port_appli)
    meme_machine = autre and hote_normalise(hote) == hote_normalise(hote_appli)

    if etat == "connecte":
        if autre:
            ecart = ("pas le même compte ou port que le reste de l'appli" if meme_machine
                     else "pas le serveur du reste de l'appli")
            texte = f"Les parcours s'exécutent sur {compte} · {ecart}"
            texte += f" ({nom})" if nom else ""
            principale = LigneBandeau("autre", texte, "revenir", f"Revenir à {nom}" if nom else "")
        else:
            debut = f"Les parcours s'exécutent sur {nom} · {compte}" if nom else (
                f"Les parcours s'exécutent sur {compte}")
            principale = LigneBandeau("meme", f"{debut} · le même serveur que le reste de l'appli")
    elif etat == "connexion":
        principale = LigneBandeau("connexion", f"Connexion à {compte}…")
    elif etat == "erreur":
        principale = LigneBandeau(
            "erreur", f"La connexion à {compte} a échoué", "se_connecter", "Se connecter…")
    else:
        principale = LigneBandeau(
            "aucun", "Pas encore connecté · chaque parcours se lit quand même sans connexion",
            "se_connecter", "Se connecter…")

    connecte = etat == "connecte"
    if not multicible:
        return Bandeau((principale,), "Autre serveur…" if connecte else "")

    # Deux lignes : chacune commence par le serveur dont elle parle.
    texte = principale.texte.replace("Les parcours s'exécutent sur ", "", 1)
    principale = LigneBandeau(
        principale.niveau, "Serveur principal : " + texte[:1].lower() + texte[1:]
        if texte.startswith("Pas ") else "Serveur principal : " + texte,
        principale.bouton, principale.libelle_bouton)
    compte_second = _compte(user_second, hote_second)
    if etat_second == "connecte":
        seconde = LigneBandeau("meme", f"Second serveur : {compte_second}")
    elif etat_second == "connexion":
        seconde = LigneBandeau("connexion", f"Second serveur : connexion à {compte_second}…")
    else:
        echec = " (la connexion a échoué)" if etat_second == "erreur" else ""
        seconde = LigneBandeau(
            "aucun", f"Second serveur : pas encore connecté{echec}",
            "second", "Connecter le second serveur")
    return Bandeau((principale, seconde), "Autre serveur…" if connecte else "")


# ============================================================================
#                  CHAMPS OPTIONNELS AVANT LE PREMIER GESTE
# ============================================================================
def champs_optionnels_a_demander(
    besoins: set[str], *, domaine: str, racine_donnees: str, deja_demande: bool
) -> set[str]:
    """Champs à demander avant le premier geste d'un parcours (une fois).

    Le domaine manque s'il est vide ; la racine des données volumineuses est
    une vraie question (dossier des stacks par défaut) : posée une fois tant
    qu'aucune racine n'est enregistrée. Rien si on a déjà demandé."""
    if deja_demande:
        return set()
    manque = set()
    if "domaine" in besoins and not (domaine or "").strip():
        manque.add("domaine")
    if "donnees" in besoins and not (racine_donnees or "").strip():
        manque.add("donnees")
    return manque
