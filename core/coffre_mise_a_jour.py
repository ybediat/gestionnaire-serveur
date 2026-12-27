"""core/coffre_mise_a_jour.py — mise à jour des programmes du coffre hors-site
(27/12/2026).

Le coffre repose sur deux programmes dont la version est FIXÉE par l'appli
(`core/coffre_restic.py`) :
- **rest-server**, le récepteur du second serveur (`IMAGE_REST_SERVER`), dont
  le compose est rangé dans le dossier du coffre et non dans celui de Dockge :
  ni Dockge ni la page Mises à jour ne le voient ;
- **restic**, sur le principal (binaire du dossier du coffre + conteneur
  officiel, dont l'étiquette est écrite dans le script de nuit) et sur le
  second serveur (conteneur du script de nettoyage).

Changer ces constantes ne change rien sur les serveurs déjà installés. Ce
module fournit de quoi les mettre à niveau depuis les pages « Coffre reçu »
(second serveur) et « Coffre hors-site » (principal), sans toucher au dépôt
ni à aucun mot de passe :

- **lire** la version en place et la comparer à celle que l'appli a validée ;
  seule une version PLUS ANCIENNE que la validée est proposée à la mise à
  jour (une appli en retard ne propose jamais de redescendre) ;
- **chercher** sur Docker Hub s'il existe plus récent que la version validée
  (simple information, avec le lien des notes de version : l'appli choisit
  la version, jamais l'utilisateur) ;
- **mettre à jour**, en gardant une copie de ce qui est remplacé
  (`*.precedent`), sous le verrou de ce qui pourrait tourner en même temps ;
  le récepteur est vérifié après coup (en marche, bonne image, toujours en
  ajout seulement) et remis comme avant tout seul si la vérification échoue ;
- **revenir à la version précédente** depuis la copie gardée.

Fonctions pures (ni Qt ni SSH), testées dans `tests/test_coffre_mise_a_jour.py`.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from core import coffre_installation as ci
from core import coffre_recu as rc
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core import updates

# ============================================================================
#                                CONSTANTES
# ============================================================================
DEPOT_REST_SERVER = "restic/rest-server"
DEPOT_RESTIC = "restic/restic"
URL_NOTES_REST_SERVER = "https://github.com/restic/rest-server/releases"
URL_NOTES_RESTIC = "https://github.com/restic/restic/releases"

# Ce qui change dans chaque version validée, relu dans les notes de version
# officielles au moment de la valider. À compléter à CHAQUE changement de
# `cr.IMAGE_REST_SERVER` ou de `cr.VERSION_RESTIC` : la carte l'affiche avant
# de proposer la mise à jour. Une version absente d'ici est présentée avec le
# seul lien des notes de version.
NOTES_VALIDEES: dict[tuple[str, str], str] = {
    ("rest-server", "0.15.0"): (
        "Correctif de sécurité sur la relecture du fichier des comptes, noms venant "
        "d'un mandataire d'authentification contrôlés plus strictement, nouvelle "
        "adresse de santé /healthz. Rien ne change pour le mode « ajout seulement », "
        "les dépôts privés ni les mots de passe déjà enregistrés."
    ),
}

# Copies gardées avant une mise à jour (même dossier que l'original).
SUFFIXE_PRECEDENT = ".precedent"
COMPOSE = "compose.yaml"
BINAIRE_PRECEDENT = cr.BINAIRE + SUFFIXE_PRECEDENT

# Étiquettes reconnues dans les fichiers : chiffres et points seulement, ce
# qui les rend sûres dans un `sed` et dans une commande.
_RE_ETIQUETTE = r"[0-9][0-9.]*"
_MOTIF_REST = f"{DEPOT_REST_SERVER}:{_RE_ETIQUETTE}"
_MOTIF_RESTIC = f"{DEPOT_RESTIC}:{_RE_ETIQUETTE}"

# Marque d'une mise à jour ou d'un retour réussi (lue, jamais montrée).
MARQUE_OK = "COFFRE_MAJ_OK"

# Codes des scripts de ce module.
CODE_OCCUPE = 75                  # nettoyage (second) ou accès au coffre (principal) en cours
CODE_TUNNEL_OUVERT = 76           # le principal est en train d'accéder au coffre
CODE_FICHIER_ABSENT = 77          # compose ou script introuvable
CODE_COPIE_DOUTEUSE = 78          # la copie gardée ne porte pas ce qu'elle devrait
CODE_SANS_COPIE = 79              # aucune copie gardée : rien à remettre
CODE_TELECHARGEMENT = 80          # image introuvable, AVANT tout changement : rien n'a changé
CODE_REMIS_COMME_AVANT = 81       # démarrage ou vérification ratés : l'ancienne version est remise
CODE_VERSION_INATTENDUE = 82      # l'image téléchargée ne dit pas la bonne version : rien n'a changé
CODE_BINAIRE = 83                 # téléchargement ou empreinte du binaire refusés : ancien en place
CODE_LIEN = 84                    # dossier du coffre atteint par un lien symbolique
CODE_ECHEC_RETOUR = 85            # retour raté ET version d'avant le retour qui ne repart pas
CODE_BINAIRE_INATTENDU = 86       # binaire installé qui n'annonce pas la version attendue
CODE_RETOUR_ANNULE = 87           # retour raté : la version d'avant le retour est remise
CODE_REMIS_SANS_MARCHE = 88       # mise à jour ratée, ancien compose remis mais qui ne repart pas
CODE_OUTIL_ABSENT = 89            # pgrep absent : impossible de savoir si le tunnel est ouvert
CODE_MONTAGE = 90                 # dossier des données différent de celui que l'appli écrirait

# Marque de la vérification des protections du récepteur : `reelle` quand la
# ligne de commande du programme qui tourne a été lue, `declaree` quand seule
# la configuration du conteneur l'a été (`docker top` sans réponse).
MARQUE_PROTECTIONS = "COFFRE_PROTECTIONS"


# ============================================================================
#                          VERSIONS ET COMPARAISON
# ============================================================================
def etiquette(image: str) -> str:
    """`restic/rest-server:0.15.0` → `0.15.0` ; "" si l'étiquette n'est pas
    un numéro (latest, absente)."""
    _depot, _sep, tag = str(image or "").strip().rpartition(":")
    return tag if _sep and re.fullmatch(_RE_ETIQUETTE, tag) else ""


VERSION_REST_SERVER = etiquette(cr.IMAGE_REST_SERVER)


def version_image(image: str, depot: str) -> str:
    """Version d'une image lue sur le serveur, "" si ce n'est pas `depot`."""
    texte = str(image or "").strip()
    if not texte.startswith(depot + ":"):
        return ""
    return etiquette(texte)


def version_programme(sortie) -> str:
    """Première ligne de `restic version` (« restic 0.20.0 compiled with… »)
    → `0.20.0` ; "" si illisible."""
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        m = re.match(r"^restic (" + _RE_ETIQUETTE + r")\s", ligne.strip() + " ")
        if m:
            return m.group(1)
    return ""


def comparer(en_place: str, validee: str) -> str:
    """`a_jour`, `a_mettre_a_jour` (plus ancienne que la validée),
    `plus_recente` (l'appli est en retard : ne jamais proposer de
    redescendre) ou `inconnue` (rien de lisible)."""
    a = updates.numeros_version(en_place or "")
    b = updates.numeros_version(validee or "")
    if not a or not b:
        return "inconnue"
    longueur = max(len(a), len(b))
    a = a + (0,) * (longueur - len(a))
    b = b + (0,) * (longueur - len(b))
    if a == b:
        return "a_jour"
    return "a_mettre_a_jour" if a < b else "plus_recente"


def note_version(programme: str, version: str) -> str:
    return NOTES_VALIDEES.get((programme, version), "")


# ============================================================================
#                 RECHERCHE D'UNE VERSION PLUS RÉCENTE (Docker Hub)
# ============================================================================
def build_digest_latest_cmd(depot: str) -> str:
    """Premier temps : digest de `:latest` (même outil que la page Mises à
    jour)."""
    if depot not in (DEPOT_REST_SERVER, DEPOT_RESTIC):
        raise ValueError("Programme inconnu.")
    return updates.build_index_digest_cmd(f"{depot}:latest")


def build_version_latest_cmd(depot: str, digest: str) -> str:
    """Second temps : numéro de version porté par ce digest."""
    if depot not in (DEPOT_REST_SERVER, DEPOT_RESTIC):
        raise ValueError("Programme inconnu.")
    propre = updates.parse_index_digest(digest) or ""
    return updates.build_latest_version_cmd(f"{depot}:latest", propre)


def phrase_recherche(nom: str, publiee: str, validee: str, url: str) -> tuple[str, str]:
    """(phrase, niveau) après la recherche. `publiee` = "" : recherche ratée."""
    lien = f'<a href="{url}">notes de version</a>'
    if not updates.numeros_version(publiee or ""):
        return (f"Impossible de savoir d'ici quelle est la dernière version de {nom} "
                f"(accès à Docker Hub, outil buildx ou python3 absent). Consultez les {lien}."), "info"
    if comparer(validee, publiee) == "plus_recente":
        return (f"Docker Hub annonce {publiee} comme dernière version de {nom}, plus ancienne "
                f"que {validee}, celle que l'appli a vérifiée : l'étiquette « latest » n'est "
                f"sans doute pas encore à jour. Consultez les {lien}."), "info"
    if comparer(validee, publiee) == "a_mettre_a_jour":
        return (f"{nom} {publiee} est publiée ; cette version de l'appli ne propose que "
                f"{validee}, la dernière qu'elle a vérifiée. Lisez les {lien} : s'il s'agit "
                "d'un correctif de sécurité, mettez l'appli à jour, puis revenez ici pour "
                "mettre le coffre à niveau."), "probleme"
    return f"{validee} est bien la dernière version publiée de {nom} ({lien}).", "reussite"


# ============================================================================
#                SECOND SERVEUR : LECTURE (ajoutée à `rc.script_lire`)
# ============================================================================
def lignes_lecture_second(section: str) -> list[str]:
    """Lignes ajoutées à la lecture de la page « Coffre reçu » (root, `$D`
    déjà connu) : image et options du récepteur, image du nettoyage, et
    versions des copies gardées. Rien de secret : `OPTIONS` seule est lue
    dans l'environnement du conteneur."""
    n = ci.NOM_CONTENEUR_REST
    return [
        f"echo {section} image-recepteur; docker inspect -f '{{{{.Config.Image}}}}' {n} 2>/dev/null",
        f"echo {section} options-recepteur; docker inspect -f "
        f"'{{{{range .Config.Env}}}}{{{{println .}}}}{{{{end}}}}' {n} 2>/dev/null | grep '^OPTIONS='",
        # Ligne de commande du programme qui tourne VRAIMENT (preuve des
        # protections). Docker exige la colonne PID (sinon « Couldn't find PID
        # field »). Sortie gardée ENTIÈRE : la filtrer sur les options ferait
        # passer un programme lancé sans elles pour « rien lu », donc protégé
        # d'après OPTIONS.
        f"echo {section} args-recepteur; docker top {n} -o pid,args 2>/dev/null",
        f"echo {section} image-nettoyage; grep -o '{_MOTIF_RESTIC}' "
        f'"$D/{cs.SCRIPT_NETTOYAGE}" 2>/dev/null | sort -u',
        f"echo {section} precedent-recepteur; grep -o '{_MOTIF_REST}' "
        f'"$D/{COMPOSE}{SUFFIXE_PRECEDENT}" 2>/dev/null | head -n 1',
        f"echo {section} precedent-nettoyage; grep -o '{_MOTIF_RESTIC}' "
        f'"$D/{cs.SCRIPT_NETTOYAGE}{SUFFIXE_PRECEDENT}" 2>/dev/null | head -n 1',
    ]


@dataclass(frozen=True)
class VersionsSecond:
    recepteur: str = ""             # version de rest-server qui tourne
    protections: bool = False       # --append-only ET --private-repos actifs
    nettoyage: str = ""             # version de restic du script de nettoyage
    nettoyage_melange: bool = False  # plusieurs versions dans le script
    precedent_recepteur: str = ""
    precedent_nettoyage: str = ""


def _unique(texte) -> tuple[str, bool]:
    """(version, plusieurs versions différentes ?)"""
    vues = {etiquette(l) for l in str(texte or "").split() if etiquette(l)}
    if len(vues) == 1:
        return vues.pop(), False
    return "", len(vues) > 1


def _deux_protections(ligne: str) -> bool:
    mots = str(ligne or "").split()
    return "--append-only" in mots and "--private-repos" in mots


def protections_actives(args: str, options: str) -> bool:
    """Les deux protections, lues sur la ligne de commande du programme qui
    tourne quand elle est lisible (une même ligne porte les deux), sinon dans
    la variable `OPTIONS` du conteneur (déclaratif seulement)."""
    lignes = [l for l in str(args or "").split("\n") if l.strip()]
    if lignes:
        return any(_deux_protections(l) for l in lignes)
    return _deux_protections(str(options or "").strip().removeprefix("OPTIONS="))


def lire_versions_second(sections: dict[str, str]) -> VersionsSecond:
    options = sections.get("options-recepteur", "")
    nettoyage, melange = _unique(sections.get("image-nettoyage", ""))
    return VersionsSecond(
        recepteur=version_image(sections.get("image-recepteur", "").split("\n")[-1], DEPOT_REST_SERVER),
        protections=protections_actives(sections.get("args-recepteur", ""), options),
        nettoyage=nettoyage,
        nettoyage_melange=melange,
        precedent_recepteur=etiquette(sections.get("precedent-recepteur", "")),
        precedent_nettoyage=etiquette(sections.get("precedent-nettoyage", "")),
    )


def phrase_recepteur(v: VersionsSecond, en_marche: bool) -> tuple[str, str]:
    """(phrase, niveau) de la ligne « Récepteur » de la carte."""
    validee = VERSION_REST_SERVER
    if not v.recepteur:
        if not en_marche:
            return "Version du récepteur illisible : il ne tourne pas en ce moment.", "info"
        return ("Version du récepteur illisible (image inattendue) : rejouez l'étape "
                "« Installer le récepteur » du parcours « Coffre hors-site »."), "probleme"
    if en_marche and not v.protections:
        if comparer(v.recepteur, validee) == "plus_recente":
            # Pas de bouton ici (jamais redescendre) : seul le parcours répare.
            return (f"DANGER : le récepteur ({v.recepteur}) ne tourne pas en mode « ajout "
                    "seulement » avec dépôts privés. Il est plus récent que la version connue "
                    f"de cette appli ({validee}) : mettez l'appli à jour, puis mettez-le à jour "
                    "depuis cette carte. En urgence, rejouez « Installer le récepteur » du "
                    f"parcours « Coffre hors-site » : il remet {validee} avec les "
                    "protections."), "probleme"
        return (f"DANGER : le récepteur ({v.recepteur}) ne tourne pas en mode « ajout "
                "seulement » avec dépôts privés. Mettez-le à jour depuis cette carte ou "
                "rejouez « Installer le récepteur » : le compose sera réécrit."), "probleme"
    etat = comparer(v.recepteur, validee)
    if etat == "a_jour":
        return f"Récepteur rest-server {v.recepteur} : à jour.", "reussite"
    if etat == "a_mettre_a_jour":
        return (f"Récepteur rest-server {v.recepteur} : la version {validee}, vérifiée par "
                "l'appli, est disponible."), "probleme"
    if etat == "plus_recente":
        return (f"Récepteur rest-server {v.recepteur}, plus récent que la version connue de "
                f"cette appli ({validee}) : mettez l'appli à jour, ne revenez pas en "
                "arrière."), "info"
    return f"Version du récepteur illisible ({v.recepteur}).", "info"


def phrase_nettoyage(v: VersionsSecond) -> tuple[str, str]:
    validee = cr.VERSION_RESTIC
    if v.nettoyage_melange:
        return ("Le script de nettoyage mélange plusieurs versions de restic : mettez-le à "
                "jour depuis cette carte."), "probleme"
    if not v.nettoyage:
        return ("Version de restic du nettoyage illisible : rejouez l'étape « Installer le "
                "nettoyage sur le second serveur »."), "info"
    etat = comparer(v.nettoyage, validee)
    if etat == "a_jour":
        return f"restic du nettoyage {v.nettoyage} : à jour.", "reussite"
    if etat == "a_mettre_a_jour":
        return (f"restic du nettoyage {v.nettoyage} : la version {validee}, vérifiée par "
                "l'appli, est disponible."), "probleme"
    return (f"restic du nettoyage {v.nettoyage}, plus récent que la version connue de cette "
            f"appli ({validee}) : mettez l'appli à jour, ne revenez pas en arrière."), "info"


def version_des_envois(versions) -> str:
    """Version de restic du principal au dernier envoi normal, lue dans la
    liste des versions du coffre (`program_version`, restic 0.17 et plus) ;
    "" si inconnue. La liste est triée, plus récentes d'abord."""
    for version in versions or ():
        if not getattr(version, "filet", "") and getattr(version, "programme", ""):
            return version.programme
    return ""


def phrase_ecart(nettoyage: str, envoi: str) -> tuple[str, str]:
    """(phrase, niveau) comparant le restic du nettoyage (ce serveur) à celui
    qui a fait le dernier envoi (le principal) ; ("", "") si rien à dire.
    Les versions de restic récentes partagent le même format de dépôt : un
    écart n'abîme rien, mais les deux côtés doivent avancer ensemble."""
    if not nettoyage or not envoi or comparer(nettoyage, envoi) in ("a_jour", "inconnue"):
        return "", ""
    return (f"Le dernier envoi du serveur principal a été fait avec restic {envoi}, le "
            f"nettoyage de ce serveur utilise restic {nettoyage} : mettez les deux à la même "
            "version (carte « Version de restic » de la page « Coffre hors-site » du "
            "principal, ou cette carte)."), "info"


def recepteur_a_mettre_a_jour(v: VersionsSecond) -> bool:
    """Mise à jour proposée : version plus ancienne que la validée, ou
    protections absentes (le compose réécrit les remet) — jamais pour
    redescendre."""
    etat = comparer(v.recepteur, VERSION_REST_SERVER)
    if etat == "plus_recente":
        return False
    return etat == "a_mettre_a_jour" or (bool(v.recepteur) and not v.protections)


def nettoyage_a_mettre_a_jour(v: VersionsSecond) -> bool:
    return v.nettoyage_melange or comparer(v.nettoyage, cr.VERSION_RESTIC) == "a_mettre_a_jour"


def retour_recepteur_possible(v: VersionsSecond) -> bool:
    """Seulement vers une version PLUS ANCIENNE que celle qui tourne : après
    une mise à jour interrompue, la copie peut porter la nouvelle version, et
    « Revenir » ferait alors avancer."""
    return comparer(v.precedent_recepteur, v.recepteur) == "a_mettre_a_jour"


def retour_nettoyage_possible(v: VersionsSecond) -> bool:
    return comparer(v.precedent_nettoyage, v.nettoyage) == "a_mettre_a_jour"


# ============================================================================
#                 SECOND SERVEUR : RÉCEPTEUR (mise à jour, retour)
# ============================================================================
def _debut_second(d: str, titre: str) -> list[str]:
    """Verrou du nettoyage (code 75), pas d'accès du principal en cours
    (tunnel ouvert : code 76), pas de lien symbolique dans le chemin."""
    return [
        f"# gs-coffre-maj {titre}",
        *rc._debut_sous_verrou(d),
        # Un tunnel ouvert (envoi, lecture, rapatriement, essai) serait coupé
        # par le redémarrage : le compte du tunnel ne fait rien d'autre.
        # Sans pgrep, le test « échouerait » et laisserait passer : refusé.
        f"command -v pgrep >/dev/null 2>&1 || exit {CODE_OUTIL_ABSENT}",
        f"if pgrep -u {cr.UTILISATEUR_TUNNEL} >/dev/null 2>&1; then exit {CODE_TUNNEL_OUVERT}; fi",
        f'[ "$(realpath -m -- "$D")" = "$D" ] || exit {CODE_LIEN}',
    ]


def _fonctions_recepteur() -> list[str]:
    """`verifier <image>` : en marche (et toujours au bout de 3 s), bonne
    image, `--append-only` et `--private-repos` déclarés dans `OPTIONS` ET,
    quand `docker top` répond, présents sur la ligne de commande du programme
    qui tourne (`P=reelle`, sinon `P=declaree`). `relancer` : le compose tel
    qu'il est, démarré. `remettre <fichier>` : ce fichier redevient le
    compose, puis relancé."""
    n = ci.NOM_CONTENEUR_REST
    etat = "docker inspect -f '{{.State.Status}}' " + n + " 2>/dev/null"
    return [
        "P=''",
        f'relancer() {{ docker compose -f "$D/{COMPOSE}" up -d >/dev/null 2>&1; }}',
        f'remettre() {{ cp -p "$1" "$D/{COMPOSE}.tmp" && mv -f "$D/{COMPOSE}.tmp" "$D/{COMPOSE}" && relancer; }}',
        "verifier() {",
        "    S=''",
        "    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do",
        f'        S=$({etat}); [ "$S" = running ] && break; sleep 1',
        "    done",
        '    [ "$S" = running ] || return 1',
        "    sleep 3",
        f'    [ "$({etat})" = running ] || return 1',
        "    [ \"$(docker inspect -f '{{.Config.Image}}' " + n + " 2>/dev/null)\" = \"$1\" ] || return 1",
        "    O=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' " + n
        + " 2>/dev/null | grep '^OPTIONS=')",
        '    case "$O" in *--append-only*) ;; *) return 1 ;; esac',
        '    case "$O" in *--private-repos*) ;; *) return 1 ;; esac',
        # Preuve : le programme lancé porte les deux options sur une même ligne.
        f"    A=$(docker top {n} -o pid,args 2>/dev/null)",
        '    if [ -n "$A" ]; then',
        "        printf '%s\\n' \"$A\" | grep -e '--append-only' | grep -q -e '--private-repos' || return 1",
        "        P=reelle",
        "    else",
        "        P=declaree",
        "    fi",
        "}",
    ]


def build_maj_recepteur_cmd(dossier: str) -> str:
    """Réécrit le compose du récepteur avec l'image validée (même fonction que
    le parcours : `ci.compose_rest_server`) après en avoir gardé une copie,
    puis le redémarre. Le fichier des comptes (`.htpasswd`), le dépôt et les
    mots de passe ne sont pas touchés. L'image est téléchargée AVANT tout
    changement (échec : code 80, rien n'a changé) ; démarrage ou vérification
    ratés : l'ancien compose est remis et redémarré (code 81)."""
    d = rc.valider_dossier(dossier)
    compose = ci.compose_rest_server(d)
    q = shlex.quote
    c, p = f'"$D/{COMPOSE}"', f'"$D/{COMPOSE}{SUFFIXE_PRECEDENT}"'
    n = ci.NOM_CONTENEUR_REST
    volume = f"      - {d}/donnees:/data"
    # Remise de l'ancien compose, revérifiée sur l'ancienne image (`$J`) :
    # 81 s'il repart comme avant, 88 sinon (la réception est à surveiller).
    remise = (f'{{ if remettre {p} && [ -n "$J" ] && verifier "$J"; then exit {CODE_REMIS_COMME_AVANT}; '
              f"else exit {CODE_REMIS_SANS_MARCHE}; fi; }}")
    lignes = _debut_second(d, "recepteur") + _fonctions_recepteur() + [
        f"[ -f {c} ] || exit {CODE_FICHIER_ABSENT}",
        # Le compose réécrit monte `$D/donnees` : refusé si le compose actuel
        # ou le conteneur en marche utilisent un autre dossier de données
        # (compose retouché, coffre déplacé) — sinon le récepteur repartirait
        # sur un dossier vide.
        f"grep -qxF -- {q(volume)} {c} || exit {CODE_MONTAGE}",
        "M=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination \"/data\"}}{{.Source}}{{end}}{{end}}' "
        f"{n} 2>/dev/null)",
        f'[ -z "$M" ] || [ "$M" = "$D/donnees" ] || exit {CODE_MONTAGE}',
        f"J=$(grep -o '{_MOTIF_REST}' {c} | head -n 1)",
        f"docker pull {q(cr.IMAGE_REST_SERVER)} >/dev/null 2>&1 || exit {CODE_TELECHARGEMENT}",
        "umask 077",
        f'cp -p {c} "$D/{COMPOSE}.precedent.tmp" && mv -f "$D/{COMPOSE}.precedent.tmp" {p} || exit 1',
        f'printf \'%s\' {q(compose)} > "$D/{COMPOSE}.tmp" && mv -f "$D/{COMPOSE}.tmp" {c} || exit 1',
        f"relancer || {remise}",
        f"verifier {q(cr.IMAGE_REST_SERVER)} || {remise}",
        f'echo "{MARQUE_PROTECTIONS} $P"',
        f"echo {MARQUE_OK}",
    ]
    return rc._sudo_sh("\n".join(lignes))


def build_retour_recepteur_cmd(dossier: str) -> str:
    """Remet le compose gardé avant la dernière mise à jour, s'il porte
    toujours les deux protections et une image de rest-server, puis vérifie
    comme une mise à jour. Le compose d'avant le retour est gardé à côté
    (`compose.yaml.apres`) : si la version précédente ne repart pas, il est
    remis et revérifié (code 87), et seulement si lui non plus ne repart pas,
    code 85 (réception coupée)."""
    d = rc.valider_dossier(dossier)
    c, p = f'"$D/{COMPOSE}"', f'"$D/{COMPOSE}{SUFFIXE_PRECEDENT}"'
    a = f'"$D/{COMPOSE}.apres"'
    annuler = (f'{{ if remettre {a} && verifier "$J"; then exit {CODE_RETOUR_ANNULE}; '
               f"else exit {CODE_ECHEC_RETOUR}; fi; }}")
    lignes = _debut_second(d, "retour-recepteur") + _fonctions_recepteur() + [
        f"[ -f {c} ] || exit {CODE_FICHIER_ABSENT}",
        f"[ -s {p} ] || exit {CODE_SANS_COPIE}",
        f"grep -q -- '--append-only' {p} && grep -q -- '--private-repos' {p} "
        f"|| exit {CODE_COPIE_DOUTEUSE}",
        f"I=$(grep -o '{_MOTIF_REST}' {p} | head -n 1)",
        f'[ -n "$I" ] || exit {CODE_COPIE_DOUTEUSE}',
        # Image du compose d'avant le retour, pour revérifier si on le remet.
        f"J=$(grep -o '{_MOTIF_REST}' {c} | head -n 1)",
        f'docker pull "$I" >/dev/null 2>&1 || exit {CODE_TELECHARGEMENT}',
        "umask 077",
        f'cp -p {c} "$D/{COMPOSE}.apres.tmp" && mv -f "$D/{COMPOSE}.apres.tmp" {a} || exit 1',
        f'cp -p {p} "$D/{COMPOSE}.tmp" && mv -f "$D/{COMPOSE}.tmp" {c} || exit 1',
        f"relancer || {annuler}",
        f'verifier "$I" || {annuler}',
        f'echo "{MARQUE_PROTECTIONS} $P"',
        f"echo {MARQUE_OK}",
    ]
    return rc._sudo_sh("\n".join(lignes))


# ============================================================================
#               SECOND SERVEUR : RESTIC DU NETTOYAGE (mise à jour, retour)
# ============================================================================
def _remplacer_image(fichier: str, image: str) -> list[str]:
    """Réécrit `fichier` (variable shell entre guillemets) avec `image` à la
    place de toute étiquette de restic, par un fichier temporaire. `image`
    est une constante de l'appli ou une variable déjà contrôlée."""
    return [
        f"sed 's#{_MOTIF_RESTIC}#'{image}'#g' {fichier} > {fichier[:-1]}.tmp\" || exit 1",
        f"chmod 700 {fichier[:-1]}.tmp\" && mv -f {fichier[:-1]}.tmp\" {fichier} || exit 1",
    ]


def build_maj_nettoyage_cmd(dossier: str) -> str:
    """Télécharge l'image validée de restic, vérifie qu'elle dit la bonne
    version, garde une copie du script de nettoyage, puis y remplace
    l'étiquette. Sous le verrou du nettoyage : jamais pendant qu'il tourne."""
    d = rc.valider_dossier(dossier)
    image = cr.IMAGE_RESTIC
    s = f'"$D/{cs.SCRIPT_NETTOYAGE}"'
    p = f'"$D/{cs.SCRIPT_NETTOYAGE}{SUFFIXE_PRECEDENT}"'
    version = re.escape(cr.VERSION_RESTIC)
    lignes = [
        "# gs-coffre-maj nettoyage",
        *rc._debut_sous_verrou(d),
        f'[ "$(realpath -m -- "$D")" = "$D" ] || exit {CODE_LIEN}',
        f"[ -f {s} ] || exit {CODE_FICHIER_ABSENT}",
        f"docker pull {image} >/dev/null || exit {CODE_TELECHARGEMENT}",
        f"docker run --rm {image} version 2>/dev/null | grep -q '^restic {version} ' "
        f"|| exit {CODE_VERSION_INATTENDUE}",
        "umask 077",
        f'cp -p {s} "$D/{cs.SCRIPT_NETTOYAGE}.precedent.tmp" && '
        f'mv -f "$D/{cs.SCRIPT_NETTOYAGE}.precedent.tmp" {p} || exit 1',
        *_remplacer_image(s, image),
        f"echo {MARQUE_OK}",
    ]
    return rc._sudo_sh("\n".join(lignes))


def build_retour_nettoyage_cmd(dossier: str) -> str:
    """Remet dans le script de nettoyage la version de restic de la copie
    gardée (le reste du script, rétention comprise, reste celui d'aujourd'hui)."""
    d = rc.valider_dossier(dossier)
    s = f'"$D/{cs.SCRIPT_NETTOYAGE}"'
    p = f'"$D/{cs.SCRIPT_NETTOYAGE}{SUFFIXE_PRECEDENT}"'
    lignes = [
        "# gs-coffre-maj retour-nettoyage",
        *rc._debut_sous_verrou(d),
        f'[ "$(realpath -m -- "$D")" = "$D" ] || exit {CODE_LIEN}',
        f"[ -f {s} ] || exit {CODE_FICHIER_ABSENT}",
        f"[ -s {p} ] || exit {CODE_SANS_COPIE}",
        f"I=$(grep -o '{_MOTIF_RESTIC}' {p} | head -n 1)",
        f'[ -n "$I" ] || exit {CODE_COPIE_DOUTEUSE}',
        f'docker pull "$I" >/dev/null || exit {CODE_TELECHARGEMENT}',
        *_remplacer_image(s, '"$I"'),
        f"echo {MARQUE_OK}",
    ]
    return rc._sudo_sh("\n".join(lignes))


# ============================================================================
#                 PRINCIPAL : LECTURE (ajoutée à `ce.build_lire_etat_cmd`)
# ============================================================================
def lignes_lecture_principal(section: str) -> list[str]:
    """Version du binaire du coffre, de sa copie gardée, et étiquettes de
    restic écrites dans le script de nuit. Lecture sans secret ni réseau."""
    b = cr._shell(cr.chemin(cr.BINAIRE))
    p = cr._shell(cr.chemin(BINAIRE_PRECEDENT))
    s = cr._shell(cr.chemin(cs.SCRIPT_ENVOI))
    return [
        f"echo {section} restic-binaire; {b} version 2>/dev/null | head -n 1",
        f"echo {section} restic-precedent; [ -x {p} ] && {p} version 2>/dev/null | head -n 1",
        f"echo {section} restic-envoi; grep -o '{_MOTIF_RESTIC}' {s} 2>/dev/null | sort -u",
    ]


@dataclass(frozen=True)
class VersionsPrincipal:
    binaire: str = ""
    precedent: str = ""
    envoi: str = ""                 # étiquette du script de nuit
    envoi_melange: bool = False


def lire_versions_principal(sections: dict[str, str]) -> VersionsPrincipal:
    envoi, melange = _unique(sections.get("restic-envoi", ""))
    return VersionsPrincipal(
        binaire=version_programme(sections.get("restic-binaire", "")),
        precedent=version_programme(sections.get("restic-precedent", "")),
        envoi=envoi,
        envoi_melange=melange,
    )


def principal_a_mettre_a_jour(v: VersionsPrincipal, envoi_installe: bool = True) -> bool:
    """Binaire plus ancien que la version validée, ou script de nuit qui ne
    l'utilise pas encore — jamais pour redescendre."""
    validee = cr.VERSION_RESTIC
    if comparer(v.binaire, validee) == "plus_recente":
        return False
    if comparer(v.binaire, validee) == "a_mettre_a_jour":
        return True
    if not envoi_installe:
        return False
    return v.envoi_melange or comparer(v.envoi, validee) == "a_mettre_a_jour"


def retour_principal_possible(v: VersionsPrincipal) -> bool:
    return bool(v.precedent) and v.precedent != v.binaire


def phrase_principal(v: VersionsPrincipal, envoi_installe: bool = True) -> tuple[str, str]:
    validee = cr.VERSION_RESTIC
    if not v.binaire:
        return ("Version de restic illisible sur ce serveur : rejouez l'étape « Installer "
                "restic sur le serveur principal » du parcours « Coffre hors-site »."), "probleme"
    etat = comparer(v.binaire, validee)
    if etat == "plus_recente":
        return (f"restic {v.binaire}, plus récent que la version connue de cette appli "
                f"({validee}) : mettez l'appli à jour, ne revenez pas en arrière."), "info"
    if etat == "a_mettre_a_jour":
        return (f"restic {v.binaire} : la version {validee}, vérifiée par l'appli, est "
                "disponible."), "probleme"
    if envoi_installe and principal_a_mettre_a_jour(v, envoi_installe):
        return (f"restic {v.binaire} est en place, mais l'envoi de nuit utilise encore un "
                "autre conteneur de restic : terminez la mise à jour."), "probleme"
    return f"restic {v.binaire} : à jour.", "reussite"


# ============================================================================
#                 PRINCIPAL : BINAIRE ET IMAGE (mise à jour, retour)
# ============================================================================
def build_maj_principal_cmd() -> str:
    """Sous le verrou du coffre (aucun envoi, lecture ni rapatriement en
    cours : code 75) :
    1. l'image validée est téléchargée D'ABORD (échec : code 80, rien n'a
       changé) ;
    2. SEULEMENT si le binaire en place n'est pas déjà à la version validée :
       copie de l'actuel en `restic.precedent`, puis binaire validé téléchargé
       et vérifié par son empreinte (`ci.script_installer_binaire`, qui laisse
       l'ancien en place au moindre échec : code 83). Relancer une mise à jour
       restée à moitié (binaire déjà neuf, envoi de nuit pas encore régénéré)
       ne touche donc ni au binaire ni à sa copie : le retour arrière reste
       possible ;
    3. version du binaire relue (code 86 : il est en place mais n'annonce pas
       la bonne version, revenir en arrière).
    Le script de nuit est régénéré ensuite par `ci.installer_envoi`."""
    b = cr._shell(cr.chemin(cr.BINAIRE))
    p = cr._shell(cr.chemin(BINAIRE_PRECEDENT))
    t = cr._shell(cr.chemin(BINAIRE_PRECEDENT + ".tmp"))
    version = re.escape(cr.VERSION_RESTIC)
    deja = f"{b} version 2>/dev/null | grep -q '^restic {version} '"
    script = "\n".join([
        "# gs-coffre-maj principal",
        cr.debut_script_verrou(),
        f"docker pull {cr.IMAGE_RESTIC} >/dev/null || exit {CODE_TELECHARGEMENT}",
        f"if ! {deja}; then",
        f"    if [ -x {b} ]; then cp -p {b} {t} && mv -f {t} {p} || exit 1; fi",
        f"    ( {ci.script_installer_binaire()}\n    ) >/dev/null || exit {CODE_BINAIRE}",
        "fi",
        f"{deja} || exit {CODE_BINAIRE_INATTENDU}",
        f"echo {MARQUE_OK}",
    ])
    return cr.verifier_commande_principal(f"sh -c {shlex.quote(script)}")


def build_retour_principal_cmd() -> str:
    """Remet le binaire gardé et, dans le script de nuit, le conteneur de la
    même version (le reste du script reste celui d'aujourd'hui)."""
    b = cr._shell(cr.chemin(cr.BINAIRE))
    p = cr._shell(cr.chemin(BINAIRE_PRECEDENT))
    t = cr._shell(cr.chemin(cr.BINAIRE + ".tmp"))
    s = cr._shell(cr.chemin(cs.SCRIPT_ENVOI))
    st = cr._shell(cr.chemin(cs.SCRIPT_ENVOI + ".tmp"))
    script = "\n".join([
        "# gs-coffre-maj retour-principal",
        cr.debut_script_verrou(),
        f"[ -x {p} ] || exit {CODE_SANS_COPIE}",
        f"V=$({p} version 2>/dev/null | head -n 1 | sed -n 's/^restic \\({_RE_ETIQUETTE}\\) .*/\\1/p')",
        f'[ -n "$V" ] || exit {CODE_COPIE_DOUTEUSE}',
        f'docker pull "{DEPOT_RESTIC}:$V" >/dev/null || exit {CODE_TELECHARGEMENT}',
        f"cp -p {p} {t} && mv -f {t} {b} || exit 1",
        f"if [ -f {s} ]; then",
        f"    sed 's#{_MOTIF_RESTIC}#{DEPOT_RESTIC}:'\"$V\"'#g' {s} > {st} "
        f"&& chmod 700 {st} && mv -f {st} {s} || exit 1",
        "fi",
        f"echo {MARQUE_OK}",
    ])
    return cr.verifier_commande_principal(f"sh -c {shlex.quote(script)}")


# ============================================================================
#                                MESSAGES
# ============================================================================
def message_geste(code: int, sortie="", retour: bool = False) -> tuple[str, str]:
    """(message, niveau) d'une mise à jour ou d'un retour en arrière."""
    texte = cr._nettoyer_sortie(sortie)
    if code == 0 and MARQUE_OK in texte:
        message = "Version précédente remise en place." if retour else "Mise à jour faite et vérifiée."
        if f"{MARQUE_PROTECTIONS} declaree" in texte.split("\n"):
            message += (" Les protections n'ont pu être lues que dans la configuration du "
                        "conteneur : seule « Vérifier la liaison », depuis le serveur principal, "
                        "prouve que le coffre refuse d'effacer.")
        return message, "reussite"
    messages = {
        CODE_OCCUPE: ("Un nettoyage ou un accès au coffre est en cours : rien n'a été changé. "
                      "Réessayez quand il sera terminé."),
        CODE_TUNNEL_OUVERT: ("Le serveur principal accède au coffre en ce moment (envoi, lecture "
                             "ou rapatriement) : rien n'a été changé. Réessayez plus tard, en "
                             "dehors de l'heure d'envoi."),
        CODE_FICHIER_ABSENT: ("Fichier du coffre introuvable sur ce serveur : rejouez l'étape "
                              "correspondante du parcours « Coffre hors-site »."),
        CODE_COPIE_DOUTEUSE: ("La copie gardée ne ressemble pas à un fichier du coffre (protection "
                              "ou version absente) : rien n'a été remis."),
        CODE_SANS_COPIE: "Aucune copie gardée : rien à remettre.",
        CODE_TELECHARGEMENT: ("Le téléchargement a échoué (accès à Internet ?) : rien n'a été "
                              "changé."),
        CODE_REMIS_COMME_AVANT: ("La nouvelle version n'a pas démarré ou n'a pas passé la "
                                 "vérification (en marche, bonne version, mode « ajout "
                                 "seulement ») : l'ancienne a été remise en place "
                                 "automatiquement."),
        CODE_VERSION_INATTENDUE: ("Le programme téléchargé n'annonce pas la version attendue : "
                                  "rien n'a été changé."),
        CODE_BINAIRE_INATTENDU: ("Le nouveau programme restic est en place mais n'annonce pas "
                                 "la version attendue : revenez à la version précédente depuis "
                                 "cette carte."),
        CODE_REMIS_SANS_MARCHE: ("DANGER : la nouvelle version n'a pas passé la vérification et "
                                 "l'ancien compose, remis, ne la passe pas non plus (récepteur "
                                 "arrêté ou sans ses protections). Consultez les journaux du "
                                 "récepteur (page Logs), puis rejouez « Installer le récepteur » "
                                 "du parcours « Coffre hors-site »."),
        CODE_OUTIL_ABSENT: ("Le programme pgrep manque sur ce serveur : impossible de savoir si "
                            "le serveur principal accède au coffre en ce moment, rien n'a été "
                            "changé. Installez le paquet procps, puis réessayez."),
        CODE_MONTAGE: ("Le récepteur range ses données ailleurs que dans le dossier que l'appli "
                       "écrirait (compose modifié à la main ou coffre déplacé) : rien n'a été "
                       "changé. Réécrire le compose ferait repartir le récepteur sur un dossier "
                       "vide : changez vous-même la seule ligne image: du compose, puis "
                       "relancez-le."),
        CODE_RETOUR_ANNULE: ("La version précédente n'a pas démarré ou n'a pas passé la "
                             "vérification : celle d'avant le retour a été remise en place et "
                             "vérifiée. Rien n'a changé."),
        CODE_BINAIRE: ("Le téléchargement de restic ou la vérification de son empreinte a échoué "
                       "(accès à github.com ?) : l'ancien programme reste en place."),
        CODE_LIEN: "Le dossier du coffre passe par un lien symbolique : rien n'a été changé.",
        CODE_ECHEC_RETOUR: ("DANGER : ni la version précédente ni celle d'avant le retour ne "
                            "repartent, la réception est coupée. Cliquez sur « Mettre à jour le "
                            "récepteur » (compose réécrit par l'appli) ; si cela échoue aussi, "
                            "consultez les journaux du récepteur (page Logs) puis rejouez "
                            "« Installer le récepteur »."),
    }
    if code in messages:
        return messages[code], "probleme"
    if code == -1:
        return ("Pas de réponse avant la fin du délai : relisez l'état avant de recommencer."), "probleme"
    return ("Le geste a échoué en route : relisez l'état de cette carte avant de "
            "recommencer."), "probleme"
