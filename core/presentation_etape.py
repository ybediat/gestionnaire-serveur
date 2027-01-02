"""core/presentation_etape.py — ce que la page « Dérouler » dit d'une étape (sans Qt).

Questions auxquelles l'écran doit répondre d'un coup d'œil, et dont la
réponse se calcule à partir des champs que le moteur connaît déjà — aucun champ
nouveau dans les parcours :

* **Où en suis-je ?** → `situation_etape` (chapitre, numéro, total),
  `segments_chapitres` (barre de progression segmentée, cliquable) ;
* **Qui agit, et avec quelle prudence ?** → `pastilles_etape` ;
* **Que va faire le bouton ?** → `ruban_action` (les `legende` des commandes,
  reprises en une phrase), puis `barre_action` : la barre collée en bas de
  l'écran, ses boutons et son bouton principal, selon l'état de l'étape ;
* **Comment se disposer ?** → `agencement` : une seule règle, la largeur.

Fonctions pures : testées directement par pytest, la page ne fait que les afficher.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from core.parcours import Etape, Etat, est_en_place

# Au-delà, le ruban résume (« … et 2 autres ») : il doit rester d'un coup d'œil.
LIGNES_RUBAN_MAX = 3


# ============================================================================
#                              OÙ EN SUIS-JE ?
# ============================================================================
@dataclass(frozen=True)
class Situation:
    section: str    # chapitre en cours ("" si le parcours n'en a pas)
    numero: int     # rang de l'étape (1 = première), comme dans la liste
    total: int      # nombre d'étapes affichées

    def texte(self) -> str:
        rang = f"étape {self.numero} sur {self.total}"
        return f"{self.section} · {rang}" if self.section else rang.capitalize()


def situation_etape(visibles: Sequence[Etape], etape_id: str) -> Situation | None:
    """Chapitre et rang de l'étape parmi les étapes **affichées**.

    Un chapitre vaut jusqu'au prochain : seule la première étape d'un chapitre
    porte `section`. Même numérotation que la liste (`_rendre_etapes`).
    """
    section = ""
    for numero, etape in enumerate(visibles, start=1):
        if etape.section:
            section = etape.section
        if etape.etape_id == etape_id:
            return Situation(section, numero, len(visibles))
    return None


@dataclass(frozen=True)
class Chapitre:
    titre: str                    # "" : étapes d'avant le premier chapitre
    etape_ids: tuple[str, ...]


def chapitres(visibles: Sequence[Etape]) -> list[Chapitre]:
    """Les étapes affichées, regroupées par chapitre (même règle que la liste :
    un nouveau chapitre commence à l'étape qui porte un `section` différent).

    Sert au compteur « 1/2 » de chaque chapitre et à la barre de progression
    segmentée. Un parcours sans aucun chapitre donne un seul groupe.
    """
    groupes: list[tuple[str, list[str]]] = []
    for etape in visibles:
        if not groupes or (etape.section and etape.section != groupes[-1][0]):
            groupes.append((etape.section, []))
        groupes[-1][1].append(etape.etape_id)
    return [Chapitre(titre, tuple(ids)) for titre, ids in groupes]


# ============================================================================
#                  QUI AGIT, AVEC QUELLE PRUDENCE ? (pastilles)
# ============================================================================
# Libellé de la pastille « sensible » : la page la colore en mise en garde.
PASTILLE_CONFIRMATION = "Vous confirmerez avant"
PASTILLE_FACULTATIVE = "Facultative"


def pastilles_etape(etape: Etape) -> tuple[str, ...]:
    """Libellés courts : qui agit (l'appli ou vous), puis les mises en garde."""
    if etape.type == "manuelle":
        pastilles = ["À faire vous-même"]
    elif etape.type == "speciale":
        pastilles = ["Geste guidé par l'appli"]
    else:
        pastilles = ["L'appli le fait"]
    if etape.optionnelle:
        pastilles.append(PASTILLE_FACULTATIVE)
    if etape.sensible:
        pastilles.append(PASTILLE_CONFIRMATION)
    return tuple(pastilles)


# ============================================================================
#                   QUE VA FAIRE LE BOUTON ? (ruban d'action)
# ============================================================================
@dataclass(frozen=True)
class RubanAction:
    titre: str                 # « Exécuter va : », « À vous de jouer »…
    lignes: tuple[str, ...]    # texte brut, une idée par ligne
    principal: str             # bouton à mettre en avant : "executer" | "suivant" | "cocher" | "aucun"


_LIEN_MD = re.compile(r"\[([^\]]+)\]\([^)]*\)")


def texte_brut(markdown: str) -> str:
    """Une légende markdown en texte simple : liens réduits à leur libellé, sans
    gras ni code. Une légende tient sur une ligne (règle testée), le résultat aussi."""
    texte = _LIEN_MD.sub(r"\1", markdown or "")
    texte = texte.replace("**", "").replace("`", "")
    return " ".join(texte.split())


def _borner(lignes: list[str]) -> tuple[str, ...]:
    if len(lignes) <= LIGNES_RUBAN_MAX:
        return tuple(lignes)
    reste = len(lignes) - (LIGNES_RUBAN_MAX - 1)
    return (*lignes[: LIGNES_RUBAN_MAX - 1],
            f"… et {reste} autres commandes (voir l'onglet « Ce que l'appli va faire »).")


def _lignes_commandes(etape: Etape, legendes: Sequence[str]) -> list[str]:
    """Une ligne par commande : sa légende, ou à défaut un renvoi sans la recopier
    (une commande brute n'explique rien)."""
    lignes = []
    for rang in range(len(etape.commandes)):
        legende = texte_brut(legendes[rang]) if rang < len(legendes) else ""
        lignes.append(legende or f"Lance la commande {rang + 1} (voir l'onglet des commandes).")
    return lignes


def _fin_de_parcours(titre_suivante: str | None) -> tuple[str, ...]:
    if titre_suivante:
        return (f"Prochaine étape : {titre_suivante}",)
    return ("C'était la dernière étape.",)


def ruban_action(
    etape: Etape,
    etat: Etat,
    legendes: Sequence[str] = (),
    titre_suivante: str | None = None,
) -> RubanAction:
    """Ce que le bouton principal va faire — ou, étape terminée, la suite.

    `legendes` : une par commande de l'étape, déjà passées par la substitution des
    jetons (vide si la commande n'en a pas). `titre_suivante` : titre de l'étape
    qui suit, `None` en fin de parcours.
    """
    suite = "suivant" if titre_suivante else "aucun"

    # Étape terminée : le ruban annonce la suite, le bouton « suivant » prend le relais.
    if etat == Etat.DEJA_FAIT:
        return RubanAction("Déjà en place sur ce serveur",
                           ("L'appli l'a constaté : rien à relancer.",
                            *_fin_de_parcours(titre_suivante)), suite)
    if etat == Etat.REUSSIE:
        return RubanAction("Étape réussie", _fin_de_parcours(titre_suivante), suite)
    if etat == Etat.COCHEE:
        return RubanAction("Étape faite", _fin_de_parcours(titre_suivante), suite)
    if etat == Etat.PASSEE:
        return RubanAction("Étape ignorée", _fin_de_parcours(titre_suivante), suite)
    if etat == Etat.NON_CONCERNEE:
        return RubanAction("Ne concerne pas ce serveur",
                           ("La condition de cette étape n'est pas remplie : rien à faire.",
                            *_fin_de_parcours(titre_suivante)), suite)

    if etat == Etat.EN_COURS:
        lignes = _lignes_commandes(etape, legendes) if etape.type == "commandes" else []
        return RubanAction("En cours…", _borner(lignes), "aucun")

    # À faire (non vérifiée, à faire, échouée).
    if etape.type == "manuelle":
        lignes = ["Suivez la consigne ci-dessus, hors de l'application."]
        if etape.blocs:
            lignes = ["Copiez les blocs de l'onglet « À coller » aux endroits indiqués."]
        lignes.append("Puis cliquez « C'est fait ».")
        return RubanAction("À vous de jouer", tuple(lignes), "cocher")

    titre = "Relancer va :" if etat == Etat.ECHOUEE else "Exécuter va :"
    if etape.type == "speciale":
        lignes = ["Réaliser un geste propre à l'application : lisez l'explication ci-dessus."]
    elif not etape.commandes:
        lignes = ["Cette étape n'exécute aucune commande."]
    else:
        lignes = _lignes_commandes(etape, legendes)
    lignes = list(_borner(lignes))
    if etape.sensible:
        lignes.append("Une confirmation vous sera demandée avant.")
    return RubanAction(titre, tuple(lignes), "executer")


# ============================================================================
#            BARRE DE PROGRESSION SEGMENTÉE (un segment par chapitre)
# ============================================================================
# États où l'étape n'attend plus rien de l'utilisateur. Plus large que
# « en place » : une étape passée ou non concernée ne bloque pas un chapitre.
_RESOLUS = frozenset(
    {Etat.DEJA_FAIT, Etat.REUSSIE, Etat.COCHEE, Etat.NON_CONCERNEE, Etat.PASSEE}
)


def est_resolue(etat: Etat | None) -> bool:
    """Vrai si l'étape ne demande plus rien (en place, passée, non concernée)."""
    return etat in _RESOLUS


@dataclass(frozen=True)
class Segment:
    titre: str      # titre du chapitre ("" : étapes d'avant le premier chapitre)
    fait: int       # étapes en place (le vert de la barre)
    total: int
    courant: bool   # chapitre de l'étape affichée, mis en avant


def segments_chapitres(
    chaps: Sequence[Chapitre], etats: Mapping[str, Etat], etape_courante: str | None
) -> list[Segment]:
    """Un segment par chapitre : combien d'étapes en place, et lequel est le courant.

    `etats` : l'état connu de chaque étape (absente = non vérifiée). Le compte
    suit `est_en_place`, comme le compteur « N/M en place » du moteur.
    """
    return [
        Segment(
            c.titre,
            sum(1 for eid in c.etape_ids if est_en_place(etats.get(eid))),
            len(c.etape_ids),
            etape_courante in c.etape_ids,
        )
        for c in chaps
    ]


def etape_cible_du_chapitre(chapitre: Chapitre, etats: Mapping[str, Etat]) -> str:
    """Où mène un clic sur un chapitre : sa première étape qui attend encore
    quelque chose, ou sa première étape si tout est déjà réglé (relecture)."""
    for eid in chapitre.etape_ids:
        if not est_resolue(etats.get(eid)):
            return eid
    return chapitre.etape_ids[0]


# ============================================================================
#                 ENCHAÎNEMENT : OÙ VA-T-IL S'ARRÊTER ?
# ============================================================================
def prochain_arret(
    visibles: Sequence[Etape],
    etats: Mapping[str, Etat],
    apres: str | None,
    second_connecte: bool = True,
) -> str | None:
    """Titre de l'étape où « Enchaîner » s'arrêtera, après l'étape `apres` (exclue).

    Mêmes règles que l'enchaînement de la page : une étape résolue est sautée ;
    il s'arrête sur une étape **manuelle** (à faire soi-même) et sur une étape
    d'un autre serveur tant que celui-ci n'est pas connecté. `None` : il ira
    jusqu'au bout du parcours (sauf échec ou confirmation refusée).
    """
    vu = apres is None
    for etape in visibles:
        if not vu:
            vu = etape.etape_id == apres
            continue
        if est_resolue(etats.get(etape.etape_id)):
            continue
        if etape.type == "manuelle":
            return etape.titre
        if etape.cible != "primaire" and not second_connecte:
            return etape.titre
    return None


@dataclass(frozen=True)
class Enchainement:
    rang: int                 # étape lancée par l'enchaînement (1 = première)
    total: int                # étapes qui restaient à faire au départ
    arret: str | None         # `prochain_arret`, None = jusqu'au bout


# ============================================================================
#                   BARRE D'ACTION (collée en bas, une ligne)
# ============================================================================
# Rôles des boutons : la page a un bouton par rôle et ne fait que montrer ceux
# que la barre demande, dans l'ordre donné, avec le style donné.
#   passer (« Ignorer ») · ne_plus_ignorer · echec_manuelle · verifier · executer
#   cocher · decocher · suivant · reessayer · copier_bilan · lire_aide
#   arreter_enchainement · arreter · connecter (ouvre la connexion des parcours)
# Styles : "principal" (le seul bouton plein), "succes" (principal vert, étape
# en place), "secondaire", "discret".
@dataclass(frozen=True)
class Bouton:
    role: str
    libelle: str
    style: str
    actif: bool = True
    info: str = ""            # info-bulle ("" : celle de la page, s'il y en a une)


# « Arrêter » : ce qu'il fait, d'après `DeroulementParcours.etat_arret`.
INFO_ARRET = {
    "possible": ("Interrompt la commande en cours et ne lance pas les suivantes. "
                 "« Vérifier » dira ensuite où en est le serveur."),
    "sans_coupure": ("La commande en cours peut aller à son terme (elle reçoit ses "
                     "données sans terminal) ; les suivantes ne partiront pas. "
                     "« Vérifier » dira ensuite où en est le serveur."),
    "verification": "Vérification en cours, quelques secondes.",
    "impossible": ("Cette étape ne peut pas être interrompue en cours de route : "
                   "attendez sa fin."),
}


def bouton_arreter(arret: str, titre_ailleurs: str = "") -> Bouton:
    """Le bouton « Arrêter » ; actif seulement pendant les commandes."""
    actif = arret in ("possible", "sans_coupure")
    info = INFO_ARRET.get(arret, INFO_ARRET["impossible"])
    if titre_ailleurs:
        info = f"Arrête l'étape qui s'exécute : « {titre_ailleurs} ». {info}"
    return Bouton("arreter", "Arrêter", "secondaire", actif, info)


@dataclass(frozen=True)
class BarreAction:
    mode: str                 # a_faire · manuelle · en_cours · en_place · terminee · echouee · enchainement · sans_connexion
    icone: str                # "", "✓", "!", "↻"
    resume: str               # une ligne (élidée par la page)
    detail: str               # texte complet, en info-bulle
    boutons: tuple[Bouton, ...]

    def principal(self) -> Bouton | None:
        """Le bouton plein de la barre — jamais plus d'un (règle testée)."""
        return next((b for b in self.boutons if b.style in ("principal", "succes")), None)


CONSIGNE_SANS_CONNEXION = (
    "Connectez-vous pour exécuter : cliquez sur l'adresse du serveur, en haut à droite."
)
# Étape manuelle lue sans connexion (27/12/2026) : « C'est fait » se range sur
# le serveur visé, il faut donc la connexion DES PARCOURS (barre du haut), qui
# peut manquer alors que le reste de l'appli est connecté. On le dit, avec un
# bouton qui l'ouvre, au lieu de faire disparaître « C'est fait » sans un mot.
CONSIGNE_COCHER_SANS_CONNEXION = "Connectez les parcours pour cocher « C'est fait »"


def premiere_phrase(markdown: str) -> str:
    """Première phrase d'un texte markdown, en texte brut (bilan en une ligne)."""
    texte = texte_brut(markdown)
    m = re.search(r"[.!?…](?=\s|$)", texte)
    return texte[: m.end()] if m else texte


def _jointure(lignes: Sequence[str]) -> str:
    return " · ".join(ligne.rstrip(".") for ligne in lignes if ligne)


def _phrase_terminee(etat: Etat) -> str:
    return {
        Etat.REUSSIE: "C'est en place.",
        Etat.DEJA_FAIT: "Déjà en place sur ce serveur.",
        Etat.COCHEE: "C'est fait.",
        Etat.PASSEE: "Étape ignorée.",
        Etat.NON_CONCERNEE: "Ne concerne pas ce serveur.",
    }[etat]


def barre_action(
    etape: Etape,
    etat: Etat,
    *,
    arret: str = "",
    en_cours_ailleurs: str = "",
    **kw,
) -> BarreAction:
    """Ce que montre la barre d'action pour l'étape affichée (`_barre_action`).

    `arret` : ce que ferait « Arrêter » pour l'étape qui s'exécute
    (`DeroulementParcours.etat_arret`). `en_cours_ailleurs` : titre de l'étape
    qui s'exécute quand ce n'est pas celle affichée — « Arrêter » vise
    toujours celle-là, et reste donc à portée depuis n'importe quelle étape."""
    barre = _barre_action(etape, etat, arret=arret, **kw)
    if (en_cours_ailleurs and etat != Etat.EN_COURS and kw.get("enchainement") is None
            and barre.mode != "sans_connexion"):
        barre = BarreAction(barre.mode, barre.icone, barre.resume, barre.detail,
                            (bouton_arreter(arret, en_cours_ailleurs), *barre.boutons))
    return barre


def _barre_action(
    etape: Etape,
    etat: Etat,
    *,
    legendes: Sequence[str] = (),
    titre_suivante: str | None = None,
    connecte: bool = True,
    suivante_lisible: bool = True,
    enchainement: Enchainement | None = None,
    bilan: str = "",
    aide_echec: bool = False,
    raison: str = "",
    commande: tuple[int, int, str] | None = None,
    arret: str = "",
) -> BarreAction:
    """Ce que montre la barre d'action pour l'étape affichée.

    `connecte` : connexion prête ET moteur construit (sinon : lecture seule).
    `suivante_lisible` : sans connexion, l'étape suivante peut-elle encore se
    lire (seules les étapes manuelles du début le peuvent). `bilan` : texte du
    bilan, déjà substitué. `raison` : dernière ligne utile de l'activité du
    serveur, pour dire en bref pourquoi une étape a échoué.
    `commande` : (rang, total, légende) de la commande qui tourne, s'il y en a
    une ; `arret` : ce que ferait « Arrêter » (`bouton_arreter`).
    """
    progression = ""
    if etat == Etat.EN_COURS and commande is not None:
        rang, total, legende = commande
        progression = f"Commande {rang} sur {total}"
        if legende:
            progression += f" · {legende.rstrip('.')}"
    # 1) Enchaînement en cours : la barre ne parle que de lui.
    if enchainement is not None:
        arret = enchainement.arret or "fin du parcours"
        resume = (f"Enchaînement · étape {enchainement.rang} sur {enchainement.total}"
                  f" · prochain arrêt : {arret}")
        if progression:
            resume += f" · {progression[0].lower()}{progression[1:]}"
        return BarreAction("enchainement", "↻", resume, resume, (
            Bouton("arreter_enchainement", "Arrêter l'enchaînement", "secondaire"),))

    # 2) En cours : ce qui tourne (« Commande k sur n · légende » quand le
    #    moteur le dit), et « Arrêter » — grisé si l'étape ne sait pas s'arrêter.
    if etat == Etat.EN_COURS:
        ruban = ruban_action(etape, etat, legendes, titre_suivante)
        lignes = ruban.lignes or ("L'appli travaille sur le serveur.",)
        arreter = (bouton_arreter(arret),)
        if progression:
            return BarreAction("en_cours", "↻", progression,
                               "\n".join((progression, *lignes)), arreter)
        return BarreAction("en_cours", "↻", "En cours · " + _jointure(lignes),
                           "\n".join(lignes), arreter)

    suivant = (Bouton("suivant", f"Étape suivante : {titre_suivante}", "principal")
               if titre_suivante else None)

    # 3) Étape résolue : le bilan en une ligne, la suite en bouton principal.
    if est_resolue(etat):
        en_place = est_en_place(etat)
        phrase = _phrase_terminee(etat)
        resume = phrase
        if bilan and en_place:
            resume = f"{phrase} {premiere_phrase(bilan)}"
        if not titre_suivante:
            resume += " C'était la dernière étape."
        boutons = []
        if etat == Etat.COCHEE and connecte:
            boutons.append(Bouton("decocher", "Décocher", "discret"))
        if etat == Etat.PASSEE and connecte:
            # « Ignorer » n'est qu'un choix : on peut y revenir.
            boutons.append(Bouton("ne_plus_ignorer", "Ne plus ignorer", "discret"))
        if bilan and en_place:
            boutons.append(Bouton("copier_bilan", "Copier le bilan", "secondaire"))
        if suivant is not None:
            boutons.append(Bouton(suivant.role, suivant.libelle,
                                  "succes" if en_place else "principal",
                                  connecte or suivante_lisible))
        detail = texte_brut(bilan) if (bilan and en_place) else resume
        return BarreAction("en_place" if en_place else "terminee", "✓" if en_place else "–",
                           resume, detail, tuple(boutons))

    manuelle = etape.type == "manuelle"
    verifiable = bool(etape.check or etape.condition)

    # 4) Lecture sans connexion : on lit, on n'agit pas — mais on dit comment
    #    agir, avec « Se connecter » à portée de main.
    connecter = Bouton("connecter", "Se connecter", "secondaire")
    if not connecte:
        if manuelle:
            ruban = ruban_action(etape, etat, legendes, titre_suivante)
            boutons = (connecter,)
            if suivant is not None:
                boutons += (Bouton("suivant", suivant.libelle, "principal", suivante_lisible),)
            resume = _jointure(ruban.lignes[:1]) or ruban.titre
            resume = f"{resume} · {CONSIGNE_COCHER_SANS_CONNEXION}" if resume \
                else CONSIGNE_COCHER_SANS_CONNEXION
            if not suivante_lisible:
                resume = CONSIGNE_SANS_CONNEXION
            return BarreAction("sans_connexion", "", resume,
                               "\n".join((*ruban.lignes, CONSIGNE_COCHER_SANS_CONNEXION + ".",
                                           CONSIGNE_SANS_CONNEXION)), boutons)
        boutons = [connecter, Bouton("verifier", "Vérifier", "secondaire", False),
                   Bouton("executer", "Exécuter…" if etape.sensible else "Exécuter",
                          "principal", False)]
        return BarreAction("sans_connexion", "", CONSIGNE_SANS_CONNEXION,
                           CONSIGNE_SANS_CONNEXION, tuple(boutons))

    # 5) Échec : la raison en bref, l'aide à portée, et réessayer.
    if etat == Etat.ECHOUEE:
        resume = "Échec · " + (raison or "l'étape n'a pas abouti : voir l'activité du serveur.")
        boutons = []
        if etape.optionnelle:
            boutons.append(Bouton("passer", "Ignorer", "discret"))
        if aide_echec:
            boutons.append(Bouton("lire_aide", "Lire l'aide", "secondaire"))
        if manuelle:
            if verifiable:
                boutons.append(Bouton("verifier", "Vérifier", "secondaire"))
            boutons.append(Bouton("cocher", "C'est fait", "principal"))
        else:
            boutons.append(Bouton("reessayer", "Réessayer…" if etape.sensible else "Réessayer",
                                  "principal"))
        return BarreAction("echouee", "!", resume, raison or resume, tuple(boutons))

    ruban = ruban_action(etape, etat, legendes, titre_suivante)
    detail = "\n".join(ruban.lignes)

    # 6) Étape à faire soi-même. Facultative : on peut l'ignorer (27/12/2026,
    #    elle ne compte plus comme « à faire » et reste distincte d'une faite).
    if manuelle:
        boutons = []
        if etape.optionnelle:
            boutons.append(Bouton("passer", "Ignorer", "discret"))
        if aide_echec:
            boutons.append(Bouton("echec_manuelle", "Ça n'a pas marché", "discret"))
        if verifiable:
            boutons.append(Bouton("verifier", "Vérifier", "secondaire"))
        boutons.append(Bouton("cocher", "C'est fait", "principal"))
        return BarreAction("manuelle", "", f"{ruban.titre} · {_jointure(ruban.lignes)}",
                           detail, tuple(boutons))

    # 7) Étape que l'appli exécute (commandes ou geste guidé).
    boutons = []
    if etape.optionnelle:
        boutons.append(Bouton("passer", "Ignorer", "discret"))
    boutons.append(Bouton("verifier", "Vérifier", "secondaire"))
    boutons.append(Bouton("executer", "Exécuter…" if etape.sensible else "Exécuter", "principal"))
    return BarreAction("a_faire", "", f"{ruban.titre} {_jointure(ruban.lignes)}", detail,
                       tuple(boutons))


# ============================================================================
#                BARRE D'ACTION D'UNE FICHE DU CATALOGUE
# ============================================================================
# Rôles en plus de ceux du déroulé :
#   voir_app · ouvrir_parcours · retour_fiche
_DERNIERE = " C'était la dernière étape."


def barre_fiche(
    barre: BarreAction,
    nom: str,
    *,
    principale: bool,
    lecture: bool = False,
    parcours_dedie: bool = False,
) -> BarreAction:
    """La barre d'action, dite avec les mots d'un catalogue (« Installer »).

    Une fiche n'a ni étape suivante, ni « Ignorer » : on installe, ou on s'en va.
    `principale` : l'installation du logiciel ; sinon, un préalable ou un
    complément, d'où l'on revient à la fiche une fois fait. `lecture` : rien à
    installer ici (SQLite, PostgreSQL qui a son propre parcours)."""
    if lecture and principale:
        if parcours_dedie:
            resume = f"{nom} s'installe avec son propre parcours."
            boutons = (Bouton("ouvrir_parcours", "Ouvrir son parcours", "principal"),)
        else:
            resume, boutons = f"{nom} : rien à installer sur le serveur.", ()
        return BarreAction("fiche", "", resume, resume, boutons)

    resume = barre.resume.replace(_DERNIERE, "")
    detail = barre.detail.replace(_DERNIERE, "")
    boutons = [b for b in barre.boutons if b.role != "passer"]
    if principale:
        resume = resume.replace("Exécuter va :", "Installer va :")
        boutons = [replace(b, libelle=b.libelle.replace("Exécuter", "Installer"))
                   if b.role == "executer" else b for b in boutons]
        if barre.mode == "en_place":
            boutons.append(Bouton("voir_app", "Voir dans App'", "succes",
                                  info="Démarrer, arrêter, lire les logs : page App'."))
    elif barre.mode in ("en_place", "terminee"):
        boutons.append(Bouton("retour_fiche", f"Revenir à {nom}",
                              "succes" if barre.mode == "en_place" else "principal"))
    return replace(barre, resume=resume, detail=detail, boutons=tuple(boutons))


# ============================================================================
#                 DISPOSITION : UNE SEULE RÈGLE, LA LARGEUR
# ============================================================================
# Largeur de la page (px) à partir de laquelle le rail des étapes reste ouvert à
# gauche ; en dessous, un bouton « Étapes » l'ouvre en tiroir.
SEUIL_RAIL = 1100
# À partir de cette largeur, le lexique s'ouvre à droite de la lecture ; en
# dessous, en petit panneau juste au-dessus de la barre d'action.
SEUIL_LEXIQUE_A_DROITE = 1360
# En dessous, « Tout vérifier » et « Enchaîner » passent dans le menu « ⋯ » :
# la barre du haut doit tenir sur une ligne.
SEUIL_BARRE_COMPLETE = 900


@dataclass(frozen=True)
class Agencement:
    rail: bool
    lexique_a_droite: bool
    barre_complete: bool
    taille_titre: int          # px, titre de l'étape


def agencement(largeur: int) -> Agencement:
    """La disposition de l'écran d'étape pour une largeur de page donnée."""
    if largeur >= SEUIL_LEXIQUE_A_DROITE:
        taille = 28
    elif largeur >= SEUIL_RAIL:
        taille = 25
    else:
        taille = 22
    return Agencement(
        rail=largeur >= SEUIL_RAIL,
        lexique_a_droite=largeur >= SEUIL_LEXIQUE_A_DROITE,
        barre_complete=largeur >= SEUIL_BARRE_COMPLETE,
        taille_titre=taille,
    )


_NUMERO_EN_TETE = re.compile(r"^\s*\d+\s*[-–.)]\s*")


def titre_sans_numero(titre: str) -> str:
    """« 1 - Base saine (…) » → « Base saine (…) » : le numéro d'ordre conseillé
    sert dans la liste des parcours, pas en tête de l'écran d'étape."""
    return _NUMERO_EN_TETE.sub("", titre or "", count=1)


# ============================================================================
#              AVANT / APRÈS (lecture `Etape.constat`, 02/01/2027)
# ============================================================================
def texte_lecture(lecture) -> str:
    """Ce qu'on affiche d'une lecture avant / après : sa sortie, ou une phrase
    quand il n'y a rien à montrer. `lecture` = (code, texte) ou None."""
    if lecture is None:
        return "(lecture impossible : la connexion n'a pas répondu)"
    code, texte = lecture
    if texte.strip():
        return texte
    return "(aucune sortie)" if code == 0 else "(rien à lire : pas encore en place)"


def constat_a_montrer(etape: Etape, etat, constats: Mapping) -> bool:
    """L'avant / après se montre après une exécution réussie de cette session,
    quand la lecture « après » a répondu. Jamais sur un simple « déjà en
    place » : il n'y a alors pas eu d'avant."""
    return bool(etape.constat) and etat == Etat.REUSSIE and constats.get("apres") is not None


# ============================================================================
#            ONGLET AFFICHÉ SELON LE MOMENT (règle de Yannis, 02/01/2027)
# ============================================================================
# L'onglet suit ce qui se passe, toujours de la même façon, pour qu'on sache
# où l'on en est sans chercher : on ouvre une étape → « Pourquoi » ; on
# l'exécute → « Ce que l'appli va faire » ; elle réussit → « Aller plus loin » ;
# elle échoue → « Si ça échoue ». Plus de souvenir de l'onglet d'avant.
ONGLETS_DU_MOMENT = {
    "ouverture": ("pourquoi",),
    "execution": ("commandes", "blocs"),
    "reussite": ("plus_loin",),
    "echec": ("echec",),
}


def onglet_du_moment(moment: str, disponibles: Sequence[str], actuel: str | None = None):
    """L'onglet à montrer pour `moment` parmi `disponibles` (dans l'ordre des
    onglets). Sans onglet prévu pour ce moment (pas d'« Aller plus loin »,
    pas d'aide d'échec) : à l'ouverture le premier onglet, sinon on reste sur
    l'onglet lu (on ne saute pas ailleurs sans raison). None si aucun onglet."""
    if not disponibles:
        return None
    for nom in ONGLETS_DU_MOMENT.get(moment, ()):
        if nom in disponibles:
            return nom
    if moment != "ouverture" and actuel in disponibles:
        return actuel
    return disponibles[0]
