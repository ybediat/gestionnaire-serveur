"""core/catalogue_logiciels.py — le catalogue de logiciels, sans Qt (25/12/2026).

Trois parcours (`catalogue`, `bases_de_donnees`, `heberger_proches`) étaient des
menus déguisés en chemins. Ils portent `presentation="catalogue"` : la page les
réunit en UN catalogue, rangé par rayon, une fiche par logiciel. Le moteur ne
change pas : une fiche est un choix d'étapes d'un parcours, avec les mêmes
`etape_id`, les mêmes checks et le même état rangé sur le serveur.

Fonctions PURES, testées par `tests/test_catalogue_logiciels.py` :

- `fiches_du_catalogue` / `ranger_en_rayons` : les fiches, puis les rayons, bâtis
  d'après ce que chaque logiciel déclare (aucun nom de rayon dans la page) ;
- `filtrer` : recherche, rayon, installés / à installer ;
- `etapes_de_la_fiche` : ce qu'il faut avant, l'installation, les compléments ;
- `parcours_vitrine` / `regrouper_familles` / `resume_catalogue` : la carte unique de la
  bibliothèque qui remplace celles des trois parcours.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Iterable, Mapping, Sequence

from core.bibliotheque_parcours import INCONNU, ResumeParcours, normaliser
from core.parcours import Etape, Etat, Logiciel, Parcours, est_en_place

try:  # l'ordre des rayons vit avec les parcours ; son absence ne casse rien
    from parcours import RAYONS
except ImportError:  # pragma: no cover — paquet parcours incomplet
    RAYONS = ()

# Identifiant de la carte unique de la bibliothèque (aucun parcours ne le porte).
ID_VITRINE = "catalogue_logiciels"
RAYON_AUTRES = "Autres"

# Filtre par état, dans l'ordre du sélecteur.
TOUS, INSTALLES, A_INSTALLER = "tous", "installes", "a_installer"
FILTRES: tuple[tuple[str, str], ...] = (
    (TOUS, "Tous"), (INSTALLES, "Installés"), (A_INSTALLER, "À installer"),
)


def est_catalogue(parcours: Parcours | None) -> bool:
    return parcours is not None and parcours.presentation == "catalogue"


# ============================================================================
#                              FICHES ET RAYONS
# ============================================================================
@dataclass(frozen=True)
class Fiche:
    """Un logiciel (ou un guide) et le parcours qui porte ses étapes."""

    parcours: Parcours
    logiciel: Logiciel

    @property
    def cle(self) -> str:
        return f"{self.parcours.parcours_id}/{self.logiciel.logiciel_id}"


@dataclass(frozen=True)
class Rayon:
    nom: str                       # "" : guides sans rayon, montrés après tous les autres
    fiches: tuple[Fiche, ...]
    guides: tuple[Fiche, ...] = ()


def fiches_du_catalogue(tous: Iterable[Parcours]) -> list[Fiche]:
    """Les fiches de tous les parcours présentés en catalogue, guides compris."""
    return [Fiche(p, lg) for p in tous if est_catalogue(p) for lg in p.logiciels]


def ranger_en_rayons(fiches: Iterable[Fiche], ordre: Sequence[str] | None = None) -> list[Rayon]:
    """Les rayons, d'après le nom que chaque logiciel déclare.

    Deux noms qui ne diffèrent que par la casse, les accents ou les espaces
    (insécables compris) sont le même rayon ; il porte le nom de la table
    d'ordre, sinon le premier rencontré. Un rayon absent de la table est créé
    quand même, après les autres et juste avant « Autres »."""
    ordre = RAYONS if ordre is None else ordre
    noms = {normaliser(nom): nom for nom in ordre}
    contenu: dict[str, tuple[list[Fiche], list[Fiche]]] = {}
    for fiche in fiches:
        logiciel = fiche.logiciel
        nom = " ".join(logiciel.rayon.split())
        if not nom and not logiciel.guide:
            nom = RAYON_AUTRES
        cle = normaliser(nom)
        noms.setdefault(cle, nom)
        contenu.setdefault(cle, ([], []))[1 if logiciel.guide else 0].append(fiche)

    rangs = {normaliser(nom): i for i, nom in enumerate(ordre)}

    def rang(cle: str) -> tuple[int, int]:
        if not cle:
            return (3, 0)
        if cle == normaliser(RAYON_AUTRES):
            return (2, 0)
        return (0, rangs[cle]) if cle in rangs else (1, 0)

    # `sorted` est stable : les rayons hors table gardent leur ordre d'apparition.
    return [Rayon(noms[cle], tuple(contenu[cle][0]), tuple(contenu[cle][1]))
            for cle in sorted(contenu, key=rang)]


def rayons_trop_proches(noms: Iterable[str], seuil: float = 0.8) -> list[tuple[str, str]]:
    """Paires de rayons distincts mais presque identiques : une faute de frappe
    (« Film et musiques ») créerait sinon un rayon en double sans rien dire."""
    noms = list(noms)
    return [
        (a, b) for i, a in enumerate(noms) for b in noms[i + 1:]
        if SequenceMatcher(None, normaliser(a), normaliser(b)).ratio() >= seuil
    ]


def rayon_du_parcours(parcours: Parcours) -> str:
    """Le rayon à ouvrir pour un lien vers ce parcours : le sien s'il n'en
    remplit qu'un (« Bases de données »), sinon "" (tout le catalogue)."""
    rayons = {normaliser(lg.rayon): lg.rayon for lg in parcours.logiciels if not lg.guide}
    return next(iter(rayons.values())) if len(rayons) == 1 else ""


# ============================================================================
#                         ÉTATS, RECHERCHE ET FILTRES
# ============================================================================
Etats = Mapping[str, Mapping[str, Etat]]      # parcours_id → etape_id → état


def est_installe(fiche: Fiche, etats: Etats) -> bool:
    """Vrai si l'étape témoin du logiciel est en place (état affiché)."""
    logiciel = fiche.logiciel
    if logiciel.guide:
        return False
    if logiciel.temoin:
        parcours_id, _, etape_id = logiciel.temoin.partition("/")
    elif logiciel.a_installer:
        parcours_id, etape_id = fiche.parcours.parcours_id, logiciel.etape_principale
    else:
        return False
    return est_en_place((etats.get(parcours_id) or {}).get(etape_id))


def peut_s_installer(fiche: Fiche) -> bool:
    """SQLite ne s'installe pas : ni « installé », ni « à installer »."""
    return fiche.logiciel.a_installer or bool(fiche.logiciel.temoin)


def texte_cherchable(fiche: Fiche) -> str:
    lg = fiche.logiciel
    return normaliser(" ".join((lg.nom, lg.accroche, lg.rayon, lg.remplace, lg.mots)))


def correspond(fiche: Fiche, requete: str) -> bool:
    """Chaque mot cherché est dans le nom, l'accroche, le rayon, ce que le
    logiciel remplace ou ses mots-clés : « Spotify » trouve Navidrome."""
    texte = texte_cherchable(fiche)
    return all(mot in texte for mot in normaliser(requete).split())


def filtrer(rayons: Iterable[Rayon], etats: Etats, *, requete: str = "", rayon: str = "",
            filtre: str = TOUS) -> list[Rayon]:
    """Les rayons à montrer, avec les seules fiches retenues. Un guide reste
    tant que rien d'autre que le rayon n'est filtré, ou si la recherche le trouve."""
    cible = normaliser(rayon)
    vus = []
    for r in rayons:
        if cible and normaliser(r.nom) != cible:
            continue
        fiches = tuple(
            f for f in r.fiches if correspond(f, requete) and (
                filtre == TOUS
                or (filtre == INSTALLES and est_installe(f, etats))
                or (filtre == A_INSTALLER and peut_s_installer(f) and not est_installe(f, etats))
            )
        )
        guides = tuple(g for g in r.guides if filtre == TOUS and correspond(g, requete))
        if fiches or guides:
            vus.append(Rayon(r.nom, fiches, guides))
    return vus


# ============================================================================
#                         LES ÉTAPES D'UNE FICHE
# ============================================================================
@dataclass(frozen=True)
class EtapesFiche:
    avant: tuple[Etape, ...]          # à lire ou à faire d'abord
    principale: Etape | None          # l'installation (None pour un guide)
    apres: tuple[Etape, ...]          # compléments, avec ce qu'ils exigent

    def toutes(self) -> tuple[Etape, ...]:
        milieu = (self.principale,) if self.principale is not None else ()
        return (*self.avant, *milieu, *self.apres)


def etapes_de_la_fiche(parcours: Parcours, logiciel: Logiciel) -> EtapesFiche:
    """Les étapes d'une fiche, tirées des étiquettes et des `requiert`.

    Un guide se lit à la suite. Pour un logiciel : ce que son installation exige
    et ses étapes écrites avant elle, puis l'installation, puis le reste. Une
    étape de présentation est fondue dans la fiche (`etape_presentee`)."""
    par_id = {e.etape_id: e for e in parcours.etapes}
    siennes = [e for e in parcours.etapes if e.logiciel == logiciel.logiciel_id]
    if logiciel.guide:
        return EtapesFiche(tuple(siennes), None, ())
    principale = par_id.get(logiciel.etape_principale)
    if principale is None:
        return EtapesFiche((), None, ())
    vues = {principale.etape_id, logiciel.presentation}

    def ajouter(etape: Etape, liste: list[Etape]) -> None:
        """L'étape, précédée de tout ce qu'elle exige, sans doublon."""
        for requis in etape.requiert:
            if requis in par_id and requis not in vues:
                ajouter(par_id[requis], liste)
        if etape.etape_id not in vues:
            vues.add(etape.etape_id)
            liste.append(etape)

    avant: list[Etape] = []
    ajouter(principale, avant)
    rang = parcours.etapes.index(principale)
    apres: list[Etape] = []
    for etape in siennes:
        ajouter(etape, avant if parcours.etapes.index(etape) < rang else apres)
    for etape_id in logiciel.avec:
        if etape_id in par_id:
            ajouter(par_id[etape_id], apres)
    return EtapesFiche(tuple(avant), principale, tuple(apres))


def logiciel_de_l_etape(parcours: Parcours, etape_id: str) -> Logiciel | None:
    """La fiche où lire une étape : la sienne, sinon la première qui la montre."""
    etape = next((e for e in parcours.etapes if e.etape_id == etape_id), None)
    if etape is None:
        return None
    for lg in parcours.logiciels:
        if lg.logiciel_id == etape.logiciel:
            return lg
    return next((lg for lg in parcours.logiciels if etape in
                 etapes_de_la_fiche(parcours, lg).toutes()), None)


_MENTION_FINALE = re.compile(r"\s*\((?:optionnel|facultatif|avancé)\)\s*$", re.IGNORECASE)


def titre_simple(titre: str) -> str:
    """« Installer Nextcloud (optionnel) » → « Installer Nextcloud » : dans un
    catalogue, tout est au choix, inutile de le répéter sur chaque ligne."""
    return _MENTION_FINALE.sub("", titre or "")


def etape_presentee(parcours: Parcours, logiciel: Logiciel, etape: Etape) -> Etape:
    """L'étape telle que la fiche la montre (copie : le moteur garde la sienne).

    L'installation porte le nom du logiciel et reçoit le texte de son étape de
    présentation, s'il en a une ; les autres perdent leur mention « (optionnel) »."""
    if logiciel.guide or etape.etape_id != logiciel.etape_principale:
        return replace(etape, titre=titre_simple(etape.titre))
    presentation = next(
        (e for e in parcours.etapes if e.etape_id == logiciel.presentation), None)
    if presentation is None:
        return replace(etape, titre=logiciel.nom)

    def joindre(champ: str) -> str:
        return "\n\n".join(t for t in (getattr(presentation, champ), getattr(etape, champ)) if t)

    return replace(etape, titre=logiciel.nom, **{
        champ: joindre(champ) for champ in ("essentiel", "explication", "aller_plus_loin")
    })


def complements_a_montrer(logiciel: Logiciel, apres: Sequence[Etape],
                          etat_de) -> list[Etape]:
    """Les compléments d'une fiche à lister, d'après `etat_de(etape_id)`.

    Un complément qui ne concerne pas ce serveur (pas de puce NVIDIA) se tait,
    et avec lui ce qui n'était là que parce qu'il l'exigeait : sans « Faire
    rejoindre votre PostgreSQL », ni le réseau `bdd` ni sa page de lecture
    n'ont de raison d'apparaître sur la fiche PostgreSQL."""
    propres = {e.etape_id for e in apres
               if e.logiciel == logiciel.logiciel_id or e.etape_id in logiciel.avec}
    besoin: set[str] = set()
    gardes: list[Etape] = []
    # À rebours : un préalable vient toujours avant l'étape qui l'exige.
    for etape in reversed(apres):
        if etat_de(etape.etape_id) == Etat.NON_CONCERNEE:
            continue
        if etape.etape_id in propres or etape.etape_id in besoin:
            gardes.append(etape)
            besoin.update(etape.requiert)
    return gardes[::-1]


def etapes_temoins(fiches: Iterable[Fiche]) -> dict[str, list[str]]:
    """Étapes témoins prises dans un AUTRE parcours que celui de leur fiche
    (PostgreSQL : `postgresql/deployer_postgres`), par parcours. « Vérifier ce
    qui est installé » les contrôle aussi, elles seules."""
    temoins: dict[str, list[str]] = {}
    for fiche in fiches:
        parcours_id, _, etape_id = fiche.logiciel.temoin.partition("/")
        if etape_id and parcours_id != fiche.parcours.parcours_id:
            liste = temoins.setdefault(parcours_id, [])
            if etape_id not in liste:
                liste.append(etape_id)
    return temoins


def a_montrer_avant(etape: Etape, etat: Etat | None) -> bool:
    """Un prérequis que l'appli contrôle seule en installant (Dockge) ne
    s'affiche que s'il manque : inutile d'en faire une ligne sur chaque fiche."""
    garde = bool(etape.check) and etape.type == "commandes" and not etape.commandes
    return not garde or etat in (Etat.A_FAIRE, Etat.ECHOUEE)


def faits(logiciel: Logiciel) -> list[tuple[str, str]]:
    """Le panneau « en bref » d'une fiche : seulement ce qui est renseigné."""
    return [(titre, valeur) for titre, valeur in (
        ("Remplace", logiciel.remplace),
        ("Il faut avant", logiciel.besoins),
        ("Pour y accéder", logiciel.acces),
    ) if valeur]


# ============================================================================
#                   LA CARTE UNIQUE DE LA BIBLIOTHÈQUE
# ============================================================================
def parcours_vitrine(fiches: Sequence[Fiche]) -> Parcours:
    """Un parcours sans étape, qui ne sert qu'à la carte de la bibliothèque. Sa
    description contient tout ce que le catalogue sait chercher : « Spotify »
    tapé dans la bibliothèque y mène aussi."""
    return Parcours(
        parcours_id=ID_VITRINE,
        titre="Catalogue de logiciels",
        description="### Cloud, films, documents, bases de données : choisissez, installez\n\n"
                    + " ".join(texte_cherchable(f) for f in fiches),
        etapes=(),
    )


def regrouper(parcours_liste: Iterable[Parcours], vitrine: Parcours) -> list[Parcours]:
    """La liste d'une famille où le premier parcours en catalogue laisse sa
    place à la carte unique, et où les suivants disparaissent."""
    resultat: list[Parcours] = []
    for parcours in parcours_liste:
        if not est_catalogue(parcours):
            resultat.append(parcours)
        elif vitrine not in resultat:
            resultat.append(vitrine)
    return resultat


def regrouper_familles(familles: Mapping[str, Sequence[Parcours]],
                       vitrine: Parcours) -> dict[str, list[Parcours]]:
    """`regrouper` sur toute la bibliothèque : UNE carte, dans la première
    famille (ordre d'affichage) qui contient un parcours en catalogue. Un
    parcours en catalogue rangé dans une autre famille n'y fait pas de seconde carte."""
    resultat: dict[str, list[Parcours]] = {}
    placee = False
    for famille, liste in familles.items():
        if placee:
            resultat[famille] = [p for p in liste if not est_catalogue(p)]
        else:
            resultat[famille] = regrouper(liste, vitrine)
            placee = vitrine in resultat[famille]
    return resultat


def compter(fiches: Iterable[Fiche], etats: Etats) -> tuple[int, int]:
    """(installés, total) des logiciels, guides exclus."""
    logiciels = [f for f in fiches if not f.logiciel.guide]
    return sum(est_installe(f, etats) for f in logiciels), len(logiciels)


def texte_compte(installes: int, total: int) -> str:
    texte = f"{total} logiciel{'s' if total > 1 else ''}"
    if installes:
        texte += f" · {installes} installé{'s' if installes > 1 else ''}"
    return texte


def resume_catalogue(fiches: Sequence[Fiche], etats: Etats) -> ResumeParcours:
    """Un menu n'est jamais « terminé » : ni pastille d'avancement ni barre,
    juste le nombre de logiciels et ceux qui sont installés."""
    installes, total = compter(fiches, etats)
    return ResumeParcours(INCONNU, installes, total, (), None, 0,
                          texte_mention=texte_compte(installes, total))
