"""core/coffre_etat.py — Ce que la page « Coffre hors-site » lit et écrit.

Fonctions pures (ni Qt ni SSH) : la commande qui relit d'un coup l'état du
coffre sur le serveur principal et sa lecture, la lecture des versions à
travers le tunnel, l'édition des éléments envoyés (texte saisi → élément
validé) et les phrases de la carte. La page (`modules/coffre.py`) ne fait
qu'afficher et enchaîner les `run_async`.

Rien ici n'affiche une sortie brute du serveur : seuls des champs lus et
validés (codes, dates, identifiants, chemins connus) deviennent du texte.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime

from core import coffre_bases as cb
from core import coffre_installation as ci
from core import coffre_mise_a_jour as mj
from core import avancement as av
from core import coffre_rapatriement as rap
from core import coffre_restic as cr
from core import coffre_scripts as cs

# Séparateur des sections de `build_lire_etat_cmd` (jamais dans un fichier).
_SECTION = "@@@COFFRE-HORS-SITE"


# ============================================================================
#                         ÉTAT RELU SUR LE PRINCIPAL
# ============================================================================
def build_lire_etat_cmd() -> str:
    """Une seule lecture, sans secret, sans tunnel : réglages, éléments,
    résultat et rapport de la dernière nuit, dossiers introuvables, case
    « mot de passe recopié », envoi installé."""
    c = cr._shell(cr.DOSSIER)
    lignes = []
    for nom in (ci.FICHIER_REGLAGES, cr.FICHIER_ELEMENTS, cr.FICHIER_ETAT, cs.FICHIER_RAPPORT,
                rap.FICHIER_ETAT_RAPATRIEMENT, cs.FICHIER_ETAT_SUR_PLACE):
        lignes.append(f"echo {_SECTION} {nom}; cat {c}/{shlex.quote(nom)} 2>/dev/null; echo")
    # Lignes « <chemin> does not exist » des envois de dossiers : la page n'en
    # garde que les chemins connus des éléments (`cr.chemins_absents`).
    lignes.append(
        f"echo {_SECTION} absents; "
        f"grep -h 'does not exist' {c}/derniere-nuit-*-dossiers.err 2>/dev/null | head -n 50"
    )
    # Messages des envois de bases : lus pour en déduire la cause d'un échec,
    # jamais affichés (`cb.expliquer_echec_base`).
    lignes.append(
        f"for f in {c}/derniere-nuit-*-base-*.err; do [ -s \"$f\" ] || continue; "
        f'echo "{_SECTION} erreur-base ${{f##*/}}"; tail -n 5 "$f" | cut -c 1-400; echo; done'
    )
    lignes.append(
        f"echo {_SECTION} mdp-recopie; "
        f"[ -s {cr._shell(cr.chemin(ci.FICHIER_MDP_RECOPIE))} ] && echo oui || echo non"
    )
    lignes.append(
        f"echo {_SECTION} envoi; {{ {ci.build_envoi_en_place_cmd()}; }} && echo oui || echo non"
    )
    # Envoi en cours : le script tient son verrou `flock` du début à la fin.
    # (Pas `pgrep -f` : la ligne de commande de cette lecture contient elle
    # aussi le chemin du script et se reconnaîtrait elle-même.)
    verrou = cr._shell(cr.chemin(cr.FICHIER_VERROU))
    lignes.append(
        f"echo {_SECTION} en-cours; "
        f"if [ -e {verrou} ] && ! flock -n {verrou} true 2>/dev/null; "
        "then echo oui; else echo non; fi"
    )
    # Restaurations sur place coupées en route : un nom d'élément par ligne.
    lignes.append(
        f"echo {_SECTION} inacheves; for f in {c}/{cs.PREFIXE_INACHEVE}*; do "
        f'[ ! -e "$f" ] || echo "${{f##*/{cs.PREFIXE_INACHEVE}}}"; done'
    )
    lignes.append(f"echo {_SECTION} avance; {rap.build_lire_avance_cmd()}")
    # Version de restic en place (carte « Version de restic »).
    lignes += mj.lignes_lecture_principal(_SECTION)
    return "; ".join(lignes)


@dataclass
class EtatCoffre:
    reglages: ci.ReglagesCoffre | None = None
    elements: list[cr.ElementCoffre] = field(default_factory=list)
    erreurs_elements: list[str] = field(default_factory=list)
    dernier_code: int | None = None
    dernier_epoch: int | None = None
    rapport: list[cs.LigneRapport] = field(default_factory=list)
    absents: str = ""
    erreurs_bases: dict[str, str] = field(default_factory=dict)   # {"<id>-<partie>": texte}
    mdp_recopie: bool = False
    envoi_installe: bool = False
    envoi_en_cours: bool = False
    # Le verrou est commun à l'envoi et au rapatriement : c'est la marque de
    # départ du rapatriement qui dit lequel des deux le tient.
    rapatriement: rap.EtatRapatriement | None = None
    rapatriement_en_cours: bool = False
    avance: av.Avance | None = None        # dernière mesure, s'il tourne
    # Restauration sur place : même fichier de résultat `<code> <epoch> <id>`.
    sur_place: rap.EtatRapatriement | None = None
    sur_place_en_cours: bool = False
    inacheves: tuple[str, ...] = ()
    restic: mj.VersionsPrincipal = field(default_factory=mj.VersionsPrincipal)

    @property
    def occupe(self) -> bool:
        """Un accès au coffre tourne sur le serveur : ni envoi, ni lecture,
        ni rapatriement ne peuvent partir."""
        return self.envoi_en_cours or self.rapatriement_en_cours or self.sur_place_en_cours


def _sections(sortie) -> dict[str, str]:
    texte = cr._nettoyer_sortie(sortie)
    sections: dict[str, list[str]] = {}
    courante = None
    for ligne in texte.split("\n"):
        if ligne.startswith(_SECTION + " "):
            courante = ligne[len(_SECTION) + 1:].strip()
            sections[courante] = []
        elif courante is not None:
            sections[courante].append(ligne)
    return {nom: "\n".join(contenu).strip() for nom, contenu in sections.items()}


def lire_etat(sortie) -> EtatCoffre:
    sections = _sections(sortie)
    etat = EtatCoffre()
    etat.reglages = ci.lire_reglages(sections.get(ci.FICHIER_REGLAGES, ""))
    etat.elements, etat.erreurs_elements = cr.lire_elements(sections.get(cr.FICHIER_ELEMENTS, ""))
    morceaux = sections.get(cr.FICHIER_ETAT, "").split()
    if len(morceaux) >= 2 and all(re.fullmatch(r"-?\d+", m) for m in morceaux[:2]):
        etat.dernier_code, etat.dernier_epoch = int(morceaux[0]), int(morceaux[1])
    etat.rapport = cs.lire_rapport(sections.get(cs.FICHIER_RAPPORT, ""))
    etat.absents = sections.get("absents", "")
    prefixe = "erreur-base derniere-nuit-"
    etat.erreurs_bases = {nom[len(prefixe):].removesuffix(".err"): texte
                          for nom, texte in sections.items() if nom.startswith(prefixe)}
    etat.mdp_recopie = sections.get("mdp-recopie", "") == "oui"
    etat.envoi_installe = sections.get("envoi", "") == "oui"
    verrou_pris = sections.get("en-cours", "") == "oui"
    etat.rapatriement = rap.lire_etat_rapatriement(sections.get(rap.FICHIER_ETAT_RAPATRIEMENT, ""))
    etat.rapatriement_en_cours = (
        verrou_pris and etat.rapatriement is not None
        and etat.rapatriement.code == rap.CODE_EN_COURS)
    if etat.rapatriement_en_cours:
        etat.avance = av.lire_avance(sections.get("avance", ""))
    etat.sur_place = rap.lire_etat_rapatriement(sections.get(cs.FICHIER_ETAT_SUR_PLACE, ""))
    etat.sur_place_en_cours = (
        verrou_pris and not etat.rapatriement_en_cours and etat.sur_place is not None
        and etat.sur_place.code == rap.CODE_EN_COURS)
    etat.envoi_en_cours = verrou_pris and not (etat.rapatriement_en_cours or etat.sur_place_en_cours)
    etat.inacheves = tuple(i for i in sections.get("inacheves", "").split()
                           if cr._RE_IDENTIFIANT.fullmatch(i))
    etat.restic = mj.lire_versions_principal(sections)
    return etat


def date_epoch(epoch) -> str:
    """JJ/MM/AAAA à HH:MM, à l'heure de ce PC."""
    try:
        return datetime.fromtimestamp(int(epoch)).strftime("%d/%m/%Y à %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "date inconnue"


_LIBELLES_PARTIES = {"dossiers": "dossiers", "pile": "compose et .env",
                     "preparation": "préparation", "ouverture": "tunnel"}


def libelle_partie(partie: str) -> str:
    if partie.startswith("base-"):
        # « base-<type>-<conteneur> » : le conteneur parle plus que le type.
        morceaux = partie[len("base-"):].split("-", 1)
        return "base " + morceaux[-1]
    return _LIBELLES_PARTIES.get(partie, partie)


def lignes_derniere_nuit(etat: EtatCoffre) -> list[tuple[str, str]]:
    """(phrase, niveau) pour chaque envoi de la dernière nuit, dans l'ordre."""
    libelles = {e.id: e.libelle for e in etat.elements}
    chemins = {e.id: e.chemins for e in etat.elements}
    resultat = []
    for ligne in etat.rapport:
        if ligne.element == "tunnel":
            resultat.append((
                "Le tunnel vers le second serveur ne s'est pas ouvert : rien n'a été envoyé.",
                "probleme",
            ))
            continue
        if ligne.element == cr.ELEMENT_LISTE:
            message, niveau = cr.expliquer_code(ligne.code)
            resultat.append((f"{cr.LIBELLE_LISTE} : {message}", niveau))
            continue
        if ligne.partie == "inachevee":
            resultat.append((
                f"{libelles.get(ligne.element, ligne.element)} : sa restauration n'est pas terminée, "
                "rien n'a été envoyé. Relancez-la depuis la page Restauration.",
                "probleme",
            ))
            continue
        if ligne.partie == "preparation":
            resultat.append((
                f"{libelles.get(ligne.element, ligne.element)} : l'application n'a pas pu "
                "être mise en maintenance ou arrêtée, rien n'a été envoyé.",
                "probleme",
            ))
            continue
        sortie = etat.absents if ligne.partie == "dossiers" else ""
        message, niveau = cr.expliquer_code(ligne.code, sortie, chemins.get(ligne.element, ()))
        if ligne.partie.startswith("base-") and ligne.code == 1:
            # Code 1 : le plus souvent, c'est la base qui n'a pas été lue.
            base = next((b for e in etat.elements if e.id == ligne.element for b in e.bases
                         if ligne.partie == f"base-{b.type}-{b.conteneur}"), None)
            if base is not None:
                cause = cb.expliquer_echec_base(
                    base, etat.erreurs_bases.get(f"{ligne.element}-{ligne.partie}", ""))
                message = (f"cette base n'a PAS été envoyée. {cause} "
                           "« Modifier… » permet de la régler et de l'essayer.")
        if cr.envoi_enregistre(ligne.code) and ligne.resume is not None:
            message = f"{message} {cr.libelle_resume(ligne.resume)}"
        nom = libelles.get(ligne.element, ligne.element)
        resultat.append((f"{nom} ({libelle_partie(ligne.partie)}) : {message}", niveau))
    return resultat


# L'envoi part chaque nuit : au-delà de ce nombre de jours sans envoi, la
# carte ne dit plus « tout est au coffre » (même marge que le bandeau des
# sauvegardes, `fraicheur_sauvegarde.SEUIL_COFFRE_JOURS`).
RETARD_ENVOI_JOURS = 2


def resume_dernier_envoi(etat: EtatCoffre, maintenant: float | None = None) -> tuple[str, str]:
    """(phrase, niveau) de la carte d'état. `maintenant` : epoch (tests)."""
    if etat.envoi_en_cours:
        precedent = (
            f" Envoi précédent : le {date_epoch(etat.dernier_epoch)}."
            if etat.dernier_code is not None else ""
        )
        return f"Un envoi est en cours sur le serveur.{precedent}", "info"
    if etat.dernier_code is None:
        return "Aucun envoi pour l'instant.", "info"
    quand = date_epoch(etat.dernier_epoch)
    if maintenant is None:
        import time
        maintenant = time.time()
    try:
        ecart = (float(maintenant) - float(etat.dernier_epoch)) / 86400.0
    except (TypeError, ValueError):
        ecart = 0.0
    if etat.dernier_code in (0, 3) and ecart > RETARD_ENVOI_JOURS:
        # Relecture du 21/12/2026 : un vieux succès restait vert alors que
        # plus rien ne partait (envoi de nuit retiré, serveur éteint).
        return (f"Dernier envoi le {quand}, il y a {int(ecart)} jours : plus rien n'est "
                "parti depuis. L'envoi de nuit est-il toujours installé ?"), "probleme"
    if etat.dernier_code == 0:
        return f"Dernier envoi le {quand} : tout est au coffre.", "reussite"
    if etat.dernier_code == cr.CODE_DEJA_EN_COURS:
        return (f"Envoi du {quand} sauté : le coffre (ou la sauvegarde locale de nuit, qui "
                "utilise les mêmes applications) était encore occupé. "
                "Cliquez sur « Envoyer maintenant » pour le rattraper."), "probleme"
    if etat.dernier_code == 3:
        # Des fichiers n'ont pas pu être lus : la version existe mais il lui
        # manque quelque chose, à voir dans le détail de la nuit.
        return (f"Dernier envoi le {quand} : enregistré, mais incomplet (des fichiers "
                "n'ont pas pu être lus, voir le détail ci-dessous)."), "probleme"
    return f"Dernier envoi le {quand} : en échec.", "probleme"


# ============================================================================
#                    VERSIONS ET PLACE (À TRAVERS LE TUNNEL)
# ============================================================================
_SEPARATEUR_STATS = "@@@COFFRE-STATS"


def script_lire_coffre(cible: cr.CibleCoffre) -> str:
    """Liste des versions puis place occupée, tunnel ouvert le temps de la
    lecture (lecture seule)."""
    corps = (
        f"{cr.build_snapshots_cmd()} || exit $?\n"
        f"echo {_SEPARATEUR_STATS}\n"
        f"{cr.build_stats_cmd()} || exit $?"
    )
    return ci._encadrer_tunnel(cible, corps)


def build_lire_coffre_cmd(cible: cr.CibleCoffre) -> str:
    return f"sh -c {shlex.quote(script_lire_coffre(cible))}"


@dataclass(frozen=True)
class LectureCoffre:
    tunnel_ferme: bool
    versions: list[cr.Version]
    stats: cr.StatsCoffre | None


def lire_coffre(sortie) -> LectureCoffre:
    texte = cr._nettoyer_sortie(sortie)
    if ci.MARQUE_TUNNEL_KO in texte.split("\n"):
        return LectureCoffre(True, [], None)
    avant, _sep, apres = texte.partition(_SEPARATEUR_STATS)
    return LectureCoffre(False, cr.lire_versions(avant), cr.lire_stats(apres))


# ============================================================================
#                          ÉDITION DES ÉLÉMENTS
# ============================================================================
def build_conteneurs_cmd() -> str:
    """Noms des conteneurs (même arrêtés), pour proposer un choix."""
    return "docker ps -a --format '{{.Names}}'"


def build_montages_cmd(conteneur: str) -> str:
    """Dossiers montés dans un conteneur (destinations), un par ligne."""
    nom = cr.valider_conteneur(conteneur)
    return (
        "docker inspect -f '{{range .Mounts}}{{.Destination}}{{\"\\n\"}}{{end}}' "
        f"{shlex.quote(nom)}"
    )


# Montages qui ne sont jamais des données à envoyer.
_MONTAGES_IGNORES = {
    "/var/run/docker.sock", "/run/docker.sock", "/etc/localtime", "/etc/timezone",
    "/etc/hosts", "/etc/resolv.conf", "/etc/hostname", "/dev/shm", "/dev/dri",
}


def lire_noms(sortie) -> list[str]:
    noms = []
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        nom = ligne.strip()
        try:
            nom = cr.valider_conteneur(nom)
        except ValueError:
            continue
        if nom not in noms:
            noms.append(nom)
    return sorted(noms, key=str.lower)


def proposer_chemins(sortie) -> list[str]:
    """Destinations des montages, sans les sockets et fichiers système, ni les
    fichiers de réglage montés un par un (`uploads.ini`…) : ils partent déjà
    avec « Compose et .env »."""
    chemins = []
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        chemin = ligne.strip()
        if not chemin or chemin in _MONTAGES_IGNORES or re.search(
                r"\.(sock|ini|conf|cnf|ya?ml|json|toml|env)$", chemin):
            continue
        try:
            chemin = cr.valider_chemin_conteneur(chemin)
        except ValueError:
            continue
        if chemin not in chemins:
            chemins.append(chemin)
    return chemins


# Dossiers de données des moteurs de base courants (images officielles et
# Bitnami). Copiés pendant que la base écrit, ils donnent une version
# « réussie » mais rarement restaurable telle quelle.
DOSSIERS_DE_BASE = (
    "/var/lib/mysql", "/var/lib/mariadb", "/var/lib/postgresql",
    "/bitnami/mariadb", "/bitnami/mysql", "/bitnami/postgresql",
)


def dossiers_de_base(chemins) -> list[str]:
    """Chemins qui sont (ou sont dans) un dossier de données de base."""
    trouves = []
    for chemin in chemins or ():
        propre = str(chemin).strip().rstrip("/")
        if any(propre == d or propre.startswith(d + "/") for d in DOSSIERS_DE_BASE):
            trouves.append(propre)
    return trouves


def avertissement_base_a_chaud(chemins, mode: str) -> str:
    """Phrase d'avertissement si un dossier de base part sans arrêt, sinon ""."""
    if mode == "arret":
        return ""
    trouves = dossiers_de_base(chemins)
    if not trouves:
        return ""
    return (
        f"Attention : {', '.join(trouves)} contient les fichiers d'une base de données. "
        "Copiés pendant que la base écrit, ils sont rarement restaurables tels quels. "
        "Choisissez « " + cr.LIBELLES_MODES["arret"] + " », ou déclarez plutôt la base "
        "(« Trouver la base ») et retirez ce dossier."
    )


def mode_propose(conteneur: str) -> str:
    """Mode de capture proposé d'après le nom du conteneur (modifiable)."""
    nom = cr._cle_comparaison(conteneur)
    if "nextcloud" in nom and "db" not in nom and "redis" not in nom:
        return "maintenance_nextcloud"
    if "opencloud" in nom:
        return "arret"
    return ""


def chemins_depuis_texte(texte) -> list[str]:
    """Un chemin par ligne (lignes vides ignorées)."""
    return [l.strip() for l in cr._normaliser(texte).split("\n") if l.strip()]


def bases_depuis_texte(texte) -> list[dict]:
    """Une base par ligne : `postgres <conteneur> [<compte>]` ou
    `mariadb <conteneur> [<compte>] [<VARIABLE_DU_MOT_DE_PASSE>]`.
    Les dictionnaires rendus sont validés par `cr.element_depuis_dict`."""
    bases = []
    for numero, ligne in enumerate(cr._normaliser(texte).split("\n"), start=1):
        mots = ligne.split()
        if not mots:
            continue
        if len(mots) < 2 or len(mots) > 4:
            raise ValueError(
                f"Ligne {numero} des bases : « type conteneur [compte] [variable] » attendu."
            )
        bases.append({
            "type": mots[0],
            "conteneur": mots[1],
            "utilisateur": mots[2] if len(mots) > 2 else "",
            "mdp_env": mots[3] if len(mots) > 3 else "",
        })
    return bases


def bases_en_texte(bases) -> str:
    lignes = []
    for b in bases:
        mots = [b.type, b.conteneur]
        if b.utilisateur or b.mdp_env:
            mots.append(b.utilisateur or ("root" if b.type == "mariadb" else "postgres"))
        if b.mdp_env:
            mots.append(b.mdp_env)
        lignes.append(" ".join(mots))
    return "\n".join(lignes)


def nouvel_element(*, libelle, conteneur, chemins_texte, mode, bases_texte, actif=True,
                   ident="", ids_pris=(), pile="") -> cr.ElementCoffre:
    """Élément validé d'après la saisie. Un nouvel élément reçoit un
    identifiant libre (suffixe -2, -3… si le nom est déjà pris) : c'est son
    étiquette au coffre, elle ne change plus ensuite."""
    if not ident:
        base = cr.slug_identifiant(libelle) or "element"
        ident, n = base, 2
        while ident in ids_pris or ident == cr.ELEMENT_LISTE:
            ident = f"{base[:44]}-{n}"
            n += 1
    return cr.element_depuis_dict({
        "id": ident,
        "libelle": libelle,
        "conteneur": conteneur,
        "chemins": chemins_depuis_texte(chemins_texte),
        "mode": mode,
        "bases": bases_depuis_texte(bases_texte),
        "actif": actif,
        "pile": pile,
    })


def description_element(element: cr.ElementCoffre) -> str:
    """Phrase courte pour la liste de la page."""
    morceaux = []
    if element.chemins:
        morceaux.append(f"{len(element.chemins)} dossier(s)")
    if element.bases:
        morceaux.append(f"{len(element.bases)} base(s)")
    if element.pile:
        morceaux.append("compose et .env")
    return ", ".join(morceaux) or "rien"


# ============================================================================
#                           ENVOI À LA DEMANDE
# ============================================================================
# Journal de l'envoi lancé à la main (remplacé à chaque envoi).
FICHIER_JOURNAL_DEMANDE = "envoi-demande.log"


def build_envoyer_maintenant_cmd() -> str:
    """Le script de nuit lui-même, lancé à la main (mêmes gardes, même
    verrou : jamais deux envois à la fois).

    Il tourne DÉTACHÉ de la connexion SSH (`setsid`, nouvelle session, sans
    terminal) : fermer l'application, une coupure réseau ou la veille du PC
    n'arrêtent pas un premier envoi qui peut durer des heures. L'application
    ne fait que suivre son journal (`tail --pid` s'arrête avec le script) ;
    `setsid -w` rend le code du script, que `wait` transmet. Arrêter le
    suivi n'arrête pas l'envoi."""
    script = cr._shell(cr.chemin(cs.SCRIPT_ENVOI))
    journal = cr._shell(cr.chemin(FICHIER_JOURNAL_DEMANDE))
    corps = (
        "umask 077\n"
        f": > {journal} || exit 1\n"
        f"setsid -w nohup {script} > {journal} 2>&1 < /dev/null &\n"
        "P=$!\n"
        f"tail -n +1 --pid=\"$P\" -f {journal}\n"
        'wait "$P"'
    )
    return f"sh -c {shlex.quote(corps)}"


def message_fin_envoi(code) -> tuple[str, str]:
    """(phrase, niveau d'historique) à la fin d'un envoi lancé à la main."""
    try:
        valeur = int(code)
    except (TypeError, ValueError):
        return "Envoi interrompu.", "probleme"
    if valeur < 0:
        # -1 : suivi arrêté ou connexion perdue. L'envoi, lui, est détaché :
        # il continue sur le serveur (voir `build_envoyer_maintenant_cmd`).
        return (
            "Suivi arrêté : l'envoi continue sur le serveur, son résultat "
            "s'affichera sur cette page à la fin.",
            "info",
        )
    if valeur == 0:
        return "Envoi au coffre terminé : tout est parti.", "reussite"
    if valeur == 3:
        return "Envoi au coffre terminé, mais incomplet (voir le détail de la dernière nuit).", "info"
    if valeur == cr.CODE_DEJA_EN_COURS:
        return ("Le coffre, ou la sauvegarde locale de nuit, est resté occupé : cet envoi "
                "n'a pas été fait."), "probleme"
    return f"Envoi au coffre en échec (code {valeur}) : voir le détail ci-dessous.", "probleme"
